"""The approve step in a real headless Chrome on its own debugging port (never the agent browser on 9222/9223): the to and
subject lines, the editable text, the three buttons, what each one stores, Undo, the stale note, a closed task and streaming mode.
Skipped when Chrome is not installed."""
import hashlib
import json
import threading
import time
import unittest
from unittest import mock

import helpers  # noqa: F401
from ftask import server
from chromecase import CHROME, ChromeCase

TEXT = "Hi Sam,\n\nWe can start on Monday 14 December.\n\nBest wishes,\nAlex"

OPENING = 45        # seconds for a whole page to open: on a busy computer 15 were not enough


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
        try:
            self.until(self.tab, "document.readyState==='complete' && " + ready, timeout=OPENING)
        except AssertionError as e:                           # seen once in many runs, and nothing said what was there instead
            there = self.js("[document.readyState, location.hash, ((document.body || {}).innerText || '').slice(0, 600)]")
            raise AssertionError("%s\nThe page that opened: %s" % (e, there)) from None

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
        self.assertTrue(self.js("document.querySelector('li.approve-step .btn.primary').disabled"), "they cannot have looked yet")
        self.until(self.tab, "!document.querySelector('li.approve-step .btn.primary').disabled")
        self.click("Approve as written")                       # they looked, and it goes through
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        f.write_text("a third")
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertIn("changed or removed a file", self.js("document.querySelector('li.approve-step .banner').textContent"))

    def test_a_swapped_file_is_said_also_when_the_card_is_drawn_again_and_the_buttons_wait(self):
        f = self.tmp / "invoice.pdf"
        f.write_text("first")
        self.store.attach_path("t/mail", str(f), by="a")
        self.open_board()
        said = "document.querySelector('li.approve-step .ap-state').textContent.startsWith('The agent changed the files')"
        main = "document.querySelector('li.approve-step .btn.primary')"
        self.js("window.early = null; new MutationObserver(() => { if (early === null && " + said + ") early = " + main + ".disabled; })"
                ".observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true }); 1")
        f.write_text("another")
        self.store.attach_path("t/mail", str(f), by="a")
        self.make(why="Something else to read as well")
        self.until(self.tab, "document.body.textContent.includes('Something else to read as well') && " + said)
        self.assertIs(self.js("early"), True)
        self.until(self.tab, "!" + main + ".disabled")
        self.assertTrue(self.js(said), "it stays until they decide")
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertEqual(self.decision()["decision"], "as_written")

    def test_a_swapped_file_is_said_also_when_the_step_moves_and_after_undo(self):
        f = self.tmp / "invoice.pdf"
        f.write_text("first")
        self.store.attach_path("t/mail", str(f), by="a")
        self.open_board()
        said = "document.querySelector('li.approve-step .ap-state').textContent.startsWith('The agent changed the files')"
        main = "document.querySelector('li.approve-step .btn.primary')"
        f.write_text("another")
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, said)
        self.make(steps=["Read the brief", "And the invoice", self.step()])
        self.until(self.tab, "document.body.textContent.includes('And the invoice')")
        self.until(self.tab, said)
        self.until(self.tab, "!" + main + ".disabled")
        self.click("Do not send")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.click("Undo")                                     # nothing changed since they decided
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertFalse(self.js(said))
        self.click("Do not send")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        f = self.tmp / "terms.pdf"                             # an extra file: the decision stands, and Undo asks again with it in sight
        f.write_text("extra")
        new = self.store.attach_path("t/mail", str(f), by="a")["file"]["id"]
        self.until(self.tab, f"!!document.querySelector('a[href*=\"/files/{new}\"]')")
        self.click("Undo")
        self.until(self.tab, said)
        self.assertTrue(self.js(main + ".disabled"))
        self.until(self.tab, "!" + main + ".disabled")

    SAID = "The agent changed the files on this task"

    def states(self):
        return self.js("[...document.querySelectorAll('li.approve-step .ap-state')].map(x => x.textContent)")

    def on_steps(self, n):
        self.until(self.tab, "document.querySelectorAll('li.approve-step').length === %d" % n)

    def swapped(self, words):
        """The board is open; the agent puts another version of the file there, and the page says so."""
        f = self.tmp / "invoice.pdf"
        f.write_text(words)
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('%s')" % self.SAID)
        self.until(self.tab, "!document.querySelector('li.approve-step .btn.primary').disabled")

    def first_file(self):
        f = self.tmp / "invoice.pdf"
        f.write_text("first")
        self.store.attach_path("t/mail", str(f), by="a")

    def test_files_they_decided_on_are_not_called_changed_when_the_text_changes_or_a_step_is_added(self):
        self.first_file()
        self.open_board()
        self.swapped("another")
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.make(steps=["Read the brief", self.step(), self.step(value="A second email")])
        self.on_steps(2)
        self.assertEqual([x.startswith(self.SAID) for x in self.states()], [False, False])
        self.make(steps=["Read the brief", self.step(value=TEXT + " More."), self.step(value="A second email")])
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertEqual([x.startswith(self.SAID) for x in self.states()], [False, False])

    def test_files_they_have_not_decided_on_are_still_called_changed_when_the_text_changes_too(self):
        self.first_file()
        self.open_board()
        self.make(steps=["Read the brief", self.step(), self.step(value="A second email")])
        self.on_steps(2)
        self.swapped("another")
        self.until(self.tab, "!document.querySelectorAll('li.approve-step')[1].querySelector('.btn.primary').disabled")      # it moved too, and waits
        self.js("document.querySelectorAll('li.approve-step')[1].querySelector('.btn.primary').click()")
        self.until(self.tab, "document.querySelectorAll('li.approve-step')[1].dataset.mode === 'decided'")
        self.make(steps=["Read the brief", self.step(value=TEXT + " More."), self.step(value="A second email")])
        self.until(self.tab, "document.querySelector('li.approve-step textarea').value.endsWith(' More.')")
        self.assertEqual([x.startswith(self.SAID) for x in self.states()], [True, False])

    def test_a_step_they_have_not_decided_on_keeps_the_warning_however_the_steps_change(self):
        a, b, new = self.step(), self.step(value="A second email"), self.step(value="A second email, reworded")
        more = self.step(value="A second email, and more")
        for name, decided, updates, want in (
                ("goes and comes back", 0, ([a], [a, b]), [False, True]),
                ("goes and comes back reworded", 0, ([a], [a, new]), [False, True]),
                ("now says the same as a decided one", 1, ([b, b],), [True, False]),
                ("reworded as the decided one above it goes", 0, ([new],), [True]),
                ("back reworded after another took its place", 0, ([a, new], [a, new, more]), [False, True, True]),
                ("back reworded after it went and another came", 0, ([a], [a, new], [a, new, more]), [False, True, True]),
                ("back reworded as the decided one is reworded too", 0, ([a], [self.step(value=TEXT + " More."), more]), [True, True]),
                ("gone, and then the decided one is reworded", 0, ([a], [self.step(value=TEXT + " More.")]), [True])):      # or it is the other one, back
            with self.subTest(name):
                key = "t/" + name.replace(" ", "-")
                put = lambda steps: self.store.upsert({"project": "P", "title": name, "key": key, "steps": ["Read the brief", *steps]}, "a")      # noqa: E731
                put([a, b])
                f = self.tmp / "invoice.pdf"
                f.write_text("first")
                self.store.attach_path(key, str(f), by="a")
                self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2", task=key)
                f.write_text("another")
                self.store.attach_path(key, str(f), by="a")
                self.until(self.tab, "[...document.querySelectorAll('li.approve-step .ap-state')].every(x => x.textContent.startsWith('%s'))" % self.SAID)
                self.until(self.tab, "!document.querySelector('li.approve-step .btn.primary').disabled")
                self.js("[...document.querySelectorAll('li.approve-step')][%d].querySelector('.btn.primary').click()" % decided)
                self.until(self.tab, "[...document.querySelectorAll('li.approve-step')][%d].dataset.mode === 'decided'" % decided)
                for steps in updates:
                    put(steps)
                    texts = json.dumps([x["value"] for x in steps])
                    self.until(self.tab, "JSON.stringify([...document.querySelectorAll('li.approve-step textarea')].map(x => x.value)) === JSON.stringify(%s)" % texts)
                self.assertEqual([x.startswith(self.SAID) for x in self.states()], want)

    def test_of_two_steps_that_say_the_same_each_is_decided_on_its_own(self):
        self.first_file()
        self.open_board()
        self.make(steps=["Read the brief", self.step(), self.step()])
        self.on_steps(2)
        self.swapped("another")
        self.assertEqual([x.startswith(self.SAID) for x in self.states()], [True, True])
        self.click("Do not send")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.until(self.tab, "!document.querySelectorAll('li.approve-step')[1].querySelector('.btn.primary').disabled")
        self.assertEqual([x.startswith(self.SAID) for x in self.states()], [False, True])

    def test_of_two_steps_that_say_the_same_the_open_one_keeps_the_warning_when_they_move_or_the_other_goes(self):
        for name, steps, want, press in (("a step comes above them", ["Read the brief", "And the invoice", self.step(), self.step()], [False, True], "Do not send"),
                                         ("one of them goes", ["Read the brief", self.step()], [True], "Do not send"),
                                         ("the step above them goes", [self.step(), self.step()], [True, True], "Approve as written"),
                                         ("the step above them moves below", [self.step(), self.step(), "Read the brief"], [True, True], "Do not send"),
                                         ("one of them goes, the other approved", ["Read the brief", self.step()], [True], "Approve as written")):
            with self.subTest(name):
                self.first_file()
                self.make(steps=["Read the brief", self.step(), self.step()])
                self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
                self.swapped("another " + name)
                self.click(press)
                self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
                self.make(steps=steps)
                kinds = json.dumps([isinstance(s, dict) for s in steps])
                self.until(self.tab, "JSON.stringify([...document.querySelectorAll('.steps > li')].map(x => x.matches('.approve-step'))) === JSON.stringify(%s)" % kinds)
                pending = self.js("[...document.querySelectorAll('li.approve-step')].map(x => x.dataset.mode === 'pending')")
                self.assertEqual([x.startswith(self.SAID) for x in self.states()], [w and p for w, p in zip(want, pending)])
                if not any(pending):                           # the page cannot tell which of the two went: after Undo it says so rather than not
                    self.click("Undo")
                    self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('%s')" % self.SAID)

    def test_the_warning_goes_only_with_a_decision_on_that_step(self):
        """The agent changes a file with the first steps on the screen; then steps (a list) and presses (place, button) follow."""
        yes, no = "Approve as written", "Do not send"
        for name, first, moves, want in (
                ("the open one of two alike steps is reworded", "A A", ((0, no), "A A1"), [False, True]),
                ("the same, the other one decided", "A A", ((1, yes), "A1 A"), [True, False]),
                ("one of two alike steps goes, and a reworded one comes", "A A", ((0, no), "A", "A A1"), [False, True]),
                ("back reworded as a decided one goes", "A X B", ((0, yes), (1, yes), "A X", "A B1"), [False, True]),
                ("its old words again, and then others", "A", ("B", (0, yes), "A", "A2"), [True]),
                ("one new step cannot stand for two", "A B", ("A1", (0, yes), "A1 B1"), [False, True]),
                ("two alike steps go and one returns", "C A A", ((1, no), "C", "C A"), [True, True]),
                ("two go and one comes, one of them decided", "A B", ((0, yes), "A1", (0, yes), "A1 B1"), [False, True]),
                ("one goes that was gone before, and a decided one is reworded", "A B", ((0, yes), "A", "A1", (0, yes), "A1 B1"), [False, True]),
                ("three alike steps, more and moved", "A B A", ((2, yes), "A A B A"), [True, True, True, True]),
                ("a decided one says the same as others now", "A B C", ((2, yes), "C C"), [True, True]),
                ("a copy of the open one comes above it", "A E", ((0, yes), "E A E"), [True, False, True]),
                ("reworded twice, decided, and a new step", "A", ("A1", "A2", (0, yes), "A2 New"), [False, False])):
            with self.subTest(name):
                key = "t/" + name.replace(" ", "-").replace(",", "")
                texts = "[...document.querySelectorAll('li.approve-step textarea')].map(x => x.value).join(' ')"
                put = lambda words: self.store.upsert({"project": "P", "title": name, "key": key,      # noqa: E731
                                                       "steps": ["Read the brief", *[self.step(value=w) for w in words.split()]]}, "a")
                put(first)
                f = self.tmp / "invoice.pdf"
                f.write_text("first")
                self.store.attach_path(key, str(f), by="a")
                self.open_board(ready=texts + " === '%s'" % first, task=key)
                f.write_text("another")
                self.store.attach_path(key, str(f), by="a")
                self.until(self.tab, "[...document.querySelectorAll('li.approve-step .ap-state')].every(x => x.textContent.startsWith('%s'))" % self.SAID)
                for m in moves:
                    if isinstance(m, str):
                        put(m)
                        self.until(self.tab, texts + " === '%s'" % m)
                        continue
                    b = "[...document.querySelectorAll('li.approve-step')[%d].querySelectorAll('button')].find(b => b.textContent === '%s')" % m
                    self.until(self.tab, "!!%s && !%s.disabled" % (b, b))
                    self.js(b + ".click(); 1")
                    self.until(self.tab, "document.querySelectorAll('li.approve-step')[%d].dataset.mode === 'decided'" % m[0])
                self.assertEqual([x.startswith(self.SAID) for x in self.states()], want)

    def test_files_they_approved_on_another_device_are_not_called_changed_when_the_text_changes(self):
        self.first_file()
        self.open_board()
        self.swapped("another")
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.make(steps=["Read the brief", self.step(value=TEXT + " More.")])
        self.until(self.tab, "document.querySelector('li.approve-step textarea').value.endsWith(' More.')")
        self.assertFalse(self.states()[0].startswith(self.SAID))

    def test_a_file_added_after_they_approved_on_another_device_is_said_after_undo(self):
        self.first_file()
        self.open_board()
        self.js("location.hash = ''; 1")                       # away from the task: its card is not drawn
        self.until(self.tab, "document.querySelectorAll('li.approve-step').length === 0")
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        time.sleep(0.05)                                       # the file is younger than the approval
        f = self.tmp / "terms.pdf"
        f.write_text("one more")
        self.store.attach_path("t/mail", str(f), by="a")
        self.js("location.hash = 'task=t/mail'; 1")
        self.until(self.tab, "document.querySelector('li.approve-step')?.dataset.mode === 'decided' && document.body.textContent.includes('terms.pdf')")
        self.click("Undo")
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('%s')" % self.SAID)

    def test_a_second_change_after_the_approval_ended_is_said_too(self):
        self.first_file()
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.open_board()
        f = self.tmp / "invoice.pdf"
        f.write_text("another")
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertIn("changed or removed a file", self.js("document.querySelector('li.approve-step .banner').textContent"))
        self.assertEqual(self.states(), [""])                  # the banner has said it
        self.swapped("a third")
        self.make(steps=["Read the brief", self.step(value=TEXT + " More.")])
        self.until(self.tab, "document.querySelector('li.approve-step textarea').value.endsWith(' More.')")
        self.assertTrue(self.states()[0].startswith(self.SAID), "also once the text is reworded")

    def test_with_the_keyboard_on_a_button_a_changed_file_moves_them_to_the_line_that_says_so(self):
        self.first_file()
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: true }); 1")
        self.assertTrue(self.js("document.activeElement.matches('.btn.primary:focus-visible')"))
        self.swapped("another")
        self.assertTrue(self.js("document.activeElement === document.querySelector('li.approve-step .ap-state')"))

    ON_LINE = "document.activeElement === document.querySelector('li.approve-step .ap-state')"

    def test_with_the_keyboard_on_a_button_a_changed_text_moves_them_to_the_line_that_says_so(self):
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: true }); 1")
        self.make(steps=["Read the brief", self.step(value=TEXT + " More.")])
        self.until(self.tab, "document.querySelector('li.approve-step textarea').value.endsWith(' More.')")
        self.assertIn("The agent changed this after you opened it", self.js("document.activeElement.textContent"))

    def test_on_the_line_the_page_does_not_scroll_when_the_card_is_drawn_again(self):
        self.make(steps=["Read the brief", self.step(value="\n\n".join(["A line of the email."] * 120))])
        self.first_file()
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: true }); 1")
        self.swapped("another")
        self.assertTrue(self.js(self.ON_LINE))
        top = "[scrollY, ...[...document.querySelectorAll('*')].filter(x => x.scrollTop).map(x => x.scrollTop)].join()"
        self.js("scrollTo(0, 0); document.querySelectorAll('*').forEach(x => { if (x.scrollTop && !x.matches('textarea')) x.scrollTop = 0; }); 1")
        before = self.js(top)
        self.make(steps=["Read the brief", self.step(value="\n\n".join(["A line of the email."] * 120))], why="Something else to read as well")
        self.until(self.tab, "document.body.textContent.includes('Something else to read as well')")
        self.assertTrue(self.js(self.ON_LINE))
        self.assertEqual(self.js(top), before)

    def test_with_the_keyboard_on_approve_my_changes_a_changed_file_moves_them_to_the_line_too(self):
        self.first_file()
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.type_text("my own words")
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: true }); 1")
        self.swapped("another")
        self.assertTrue(self.js(self.ON_LINE))
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "my own words")

    def test_with_the_mouse_a_changed_file_does_not_move_the_focus(self):
        self.first_file()
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: false }); 1")
        self.swapped("another")
        self.assertFalse(self.js(self.ON_LINE))

    def test_with_the_keyboard_on_a_button_a_text_changed_after_they_decided_keeps_the_focus_in_the_step(self):
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        for text, button in ((TEXT + " More.", "Undo"), (TEXT + " Yet more.", "Approve as written")):
            with self.subTest(button):
                self.until(self.tab, "[...document.querySelectorAll('li.approve-step button')].some(b => b.textContent === '%s' && !b.disabled)" % button)
                self.js("[...document.querySelectorAll('li.approve-step button')].find(b => b.textContent === '%s').focus({ focusVisible: true }); 1" % button)
                self.make(steps=["Read the brief", self.step(value=text)])
                self.until(self.tab, "document.querySelector('li.approve-step textarea').value.endsWith(%s)" % json.dumps(text[-10:]))
                self.assertIn("changed after you approved it", self.js("document.activeElement.textContent"))
                self.assertTrue(self.js("document.activeElement.matches('li.approve-step .banner')"))
        self.make(steps=["Read the brief", self.step(value=text)], why="Something else to read as well")
        self.until(self.tab, "document.body.textContent.includes('Something else to read as well')")
        self.assertTrue(self.js("document.activeElement.matches('li.approve-step .banner')"), "the card was drawn again")

    def test_a_button_that_goes_under_the_keyboard_leaves_the_focus_on_the_line_that_says_why(self):
        self.first_file()
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        on = lambda label: self.js("[...document.querySelectorAll('li.approve-step button')].find(b => b.textContent === '%s').focus({ focusVisible: true }); 1" % label)      # noqa: E731
        mode = lambda m: self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === '%s'" % m)      # noqa: E731
        at = lambda css: self.assertTrue(self.js("document.activeElement.matches('li.approve-step %s')" % css), self.js("document.activeElement.outerHTML.slice(0, 200)"))      # noqa: E731
        on("Approve as written")
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")      # on another device
        mode("decided")
        at(".ap-state")
        on("Undo")
        self.store.set_approval("t/mail", 1, "clear", actor="founder")
        mode("pending")
        at(".ap-hint")
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        mode("decided")
        on("Undo")
        f = self.tmp / "invoice.pdf"
        f.write_text("another")
        self.store.attach_path("t/mail", str(f), by="a")
        mode("pending")
        at(".banner")

    def test_the_page_does_not_scroll_to_a_text_that_changed_after_they_decided(self):
        long = "\n\n".join(["A line of the email."] * 120)
        self.make(steps=["Read the brief", self.step(value=long), self.step(value="Two")])
        self.store.set_approval("t/mail", 2, "as_written", actor="founder")
        self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelectorAll('li.approve-step textarea')[1].focus({ preventScroll: true }); 1")
        top = "[scrollY, ...[...document.querySelectorAll('*')].filter(x => x.scrollTop).map(x => x.scrollTop)].join()"
        before = self.js(top)
        self.make(steps=["Read the brief", self.step(value=long), self.step(value="Two more")])
        self.until(self.tab, "document.querySelectorAll('li.approve-step textarea')[1].value === 'Two more'")
        self.assertTrue(self.js("document.activeElement.matches('li.approve-step .banner')"))
        self.assertEqual(self.js(top), before)

    def test_files_they_declined_with_on_another_device_are_not_called_changed_after_undo(self):
        self.first_file()
        self.open_board()
        self.swapped("another")
        self.store.set_approval("t/mail", 1, "refused", actor="founder")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.click("Undo")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertFalse(self.states()[0].startswith(self.SAID))

    def test_undo_with_a_key_does_not_scroll_away_from_the_buttons_of_a_long_text(self):
        self.make(steps=["Read the brief", self.step(value="\n\n".join(["A line of the email."] * 120))])
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        undo = "[...document.querySelectorAll('li.approve-step button')].find(b => b.textContent === 'Undo')"
        self.until(self.tab, "!!" + undo)
        top = "Math.round(document.querySelector('li.approve-step').getBoundingClientRect().top)"
        self.js("(b => { b.scrollIntoView({ block: 'center' }); b.focus({ focusVisible: true, preventScroll: true }); })(%s); 1" % undo)
        before = self.js(top)
        self.assertLess(before, -500, "the step starts far above")
        self.js(undo + ".click(); 1")
        self.until(self.tab, "document.activeElement.matches('li.approve-step .ap-hint')")
        self.assertLess(abs(self.js(top) - before), 300)

    def test_a_question_that_is_reworded_under_them_does_not_hold_the_card(self):
        q = {"project": "Studio", "title": "Q", "key": "t/q"}
        ask = lambda text, *more: self.store.upsert(dict(q, steps=[{"text": text, "choices": ["Yes", "No"]}, *more]), actor="agent")      # noqa: E731
        ask("Send it?")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('.q-own input').focus(); 1")
        ask("Send it now?")
        self.js("document.querySelector('.choice').click(); 1")
        self.until(self.tab, "document.querySelector('.q-text').textContent === 'Send it now?'")
        ask("Send it now?", "And one more thing")
        self.until(self.tab, "document.body.textContent.includes('And one more thing')")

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

    def test_a_press_with_a_key_on_a_step_that_changed_or_went_leaves_the_focus_on_the_card(self):
        for name, steps, css in (("reworded", ["Read the brief", self.step(value=self.NEW)], "li.approve-step .ap-moved"), ("gone", ["Read the brief"], ":is(h3, .step-gone)")):
            with self.subTest(name):
                self.make()
                self.open_board()
                self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
                self.make(steps=steps)
                self.js("(b => { b.focus({ focusVisible: true }); b.click(); })(document.querySelector('li.approve-step .btn.primary')); 1")
                self.until(self.tab, "document.activeElement.matches('%s')" % css)
                if name == "gone":                             # which of the two: the list that came first; the notice does not hold the card either
                    self.js("(x => { x.tabIndex = -1; x.focus(); })(document.querySelector('.step-gone')); 1")
                self.make(steps=[*steps, "And one more thing"])
                self.until(self.tab, "document.body.textContent.includes('And one more thing')")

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


class StepFileTests(ApproveUiCase):
    """A file an agent put on one step (`ftask attach --step N`) is on the screen at that step, whatever kind of step it is, also when
    it came while the page was open: on an approve step their approval goes with the files on the task."""

    def put(self, words, step, key="t/mail", name="quote.pdf"):
        f = self.tmp / name
        f.write_text(words)
        return self.store.attach_path(key, str(f), step_index=step, by="a")["file"]["id"]

    def links(self, sel="li.approve-step"):
        return self.js("[...document.querySelectorAll('%s .frow a[href$=\"/download\"]')].filter(a => a.offsetParent).map(a => +a.getAttribute('href').split('/')[3])" % sel)

    def test_a_file_on_an_approve_step_is_shown_above_its_buttons_and_so_is_the_one_that_replaces_it(self):
        old = self.put("first", 1)
        self.open_board()
        self.assertEqual(self.links(), [old])
        self.assertTrue(self.js("(() => { const a = document.querySelector('li.approve-step .frow'), b = document.querySelector('li.approve-step textarea');"
                                " return a.getBoundingClientRect().bottom <= b.getBoundingClientRect().top; })()"))
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertEqual(self.links(), [old])
        new = self.put("another", 1)
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertEqual(self.links(), [new])

    def test_the_first_file_on_an_approve_step_shows_while_the_page_is_open(self):
        self.open_board()
        self.assertEqual(self.js("[...document.querySelectorAll('li.approve-step .attach')].reduce((n, z) => n + z.getClientRects().length, 0)"), 0, "no empty space without files")
        new = self.put("first", 1)
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('The agent changed the files')")
        self.assertEqual(self.links(), [new])

    def test_a_file_on_an_approve_step_shows_while_they_are_typing_and_their_words_stay(self):
        self.open_board()
        self.js("document.querySelector('li.approve-step textarea').focus(); 1")
        self.type_text("My own words")
        new = self.put("first", 1)
        self.until(self.tab, "!!document.querySelector('li.approve-step .frow')")
        self.assertEqual(self.links(), [new])
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "My own words")

    def test_a_file_that_comes_to_a_plain_step_or_a_question_shows_while_the_page_is_open(self):
        self.store.upsert({"project": "Studio", "title": "Other kinds", "key": "t/all", "steps": ["Read it", {"text": "Which one?", "choices": ["A", "B"]}, "Send it"]}, actor="agent")
        first = self.put("one", 2, "t/all", "how.pdf")         # there before the page was opened
        self.open_board(task="t/all", ready="document.querySelectorAll('ol.steps > li').length === 3")
        self.assertEqual(self.links("ol.steps > li:nth-child(3)"), [first])
        for i in (0, 1):
            new = self.put("file %d" % i, i, "t/all", "f%d.pdf" % i)
            sel = "ol.steps > li:nth-child(%d)" % (i + 1)
            self.until(self.tab, "!!document.querySelector('%s .frow')" % sel)
            self.assertEqual(self.links(sel), [new])

    def test_on_air_a_file_on_an_approve_step_is_not_in_the_page_and_shows_once_streaming_mode_is_off(self):
        self.put("first", 1, name="Hendersons-quote.pdf")
        self.open_board("?stream=1")
        self.assertFalse(self.js("document.documentElement.outerHTML.includes('Henderson')"))
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); 1")
        self.until(self.tab, "!!document.querySelector('li.approve-step textarea')")
        self.assertEqual(len(self.links()), 1)

    def test_a_file_on_a_step_that_is_not_on_the_card_yet_is_shown_under_files_while_they_type(self):
        self.open_board()
        self.js("document.querySelector('li.approve-step textarea').focus(); 1")
        self.type_text("My own words")
        self.make(steps=["Read the brief", self.step(), "Look at the plan"])
        new = self.put("the plan", 2, name="plan.pdf")
        self.until(self.tab, "!!document.querySelector('.frow')")
        self.assertEqual(self.links(".files-sec"), [new])
        self.make(steps=["Read the brief", self.step()])       # and gone again: once, not at its old step as well
        self.until(self.tab, "document.querySelectorAll('.frow').length === 1")
        self.assertEqual(self.links(".files-sec"), [new])
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "My own words")

    def test_a_file_on_an_old_press_done_step_that_is_not_drawn_is_under_files(self):
        new = self.put("the plan", 1)
        with self.store._conn() as c:                          # such a step is dropped from new tasks; an old one can have it
            c.execute("UPDATE tasks SET steps = ? WHERE key = 't/mail'", (json.dumps([{**self.step()}, {"text": "Press Done"}]),))
        self.open_board()
        self.assertEqual(self.js("document.querySelectorAll('ol.steps > li').length"), 1)
        self.assertEqual(self.links(".files-sec"), [new])

    def ask(self, **kw):
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": [{"text": "Which one?", "choices": ["A", "B"], **kw}]}, actor="agent")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")

    LIVE = "[...document.querySelectorAll('.choice')].every(b => !b.disabled)"

    def test_the_answers_wait_when_a_file_moves_them_however_it_comes(self):
        def two(**kw):
            self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Read it", {"text": "Which one?", "choices": ["A", "B"]}], **kw}, actor="agent")
        two()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.assertTrue(self.js(self.LIVE))
        self.js("window.early = null; new MutationObserver(() => { const n = document.querySelectorAll('.steps .frow').length; if (n !== (window.had || 0)) { had = n;"
                " early = [...document.querySelectorAll('.choice')].every(b => b.disabled); } }).observe(document.body, { childList: true, subtree: true }); 1")
        for n, step, more in ((1, 1, {}), (2, 0, {}), (3, 1, {"why": "Drawn again as well"})):      # on it, on the step above it, with another change
            if more:
                two(**more)
            self.put("file %d" % n, step, "t/q", "f%d.pdf" % n)
            self.until(self.tab, "window.had === %d" % n)
            self.assertIs(self.js("early"), True, n)
            self.until(self.tab, self.LIVE)

    def test_the_wait_of_the_answers_is_not_ended_by_a_card_drawn_again_or_an_earlier_file(self):
        self.ask()
        self.put("one", 0, "t/q")
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        self.js("window.t0 = performance.now(); window.live = 0; setInterval(() => { if (!live && %s) live = performance.now(); }, 20); 1" % self.LIVE)
        self.store.upsert({"key": "t/q", "project": "Studio", "title": "Q", "why": "Read this first", "steps": [{"text": "Which one?", "choices": ["A", "B"]}]}, actor="agent")
        self.put("two", 0, "t/q", "b.pdf")
        self.js("window.t1 = 0; new MutationObserver(() => { if (!t1 && document.querySelectorAll('.steps .frow').length === 2) t1 = performance.now(); })"
                ".observe(document.body, { childList: true, subtree: true }); document.dispatchEvent(new Event('visibilitychange')); 1")
        self.until(self.tab, "t1 && live")
        self.assertLess(self.js("t1 - t0"), 1500, "the second file came within the wait for the first")
        self.assertGreater(self.js("live - t1"), 1200)

    def test_a_file_on_a_new_step_shows_on_a_card_that_was_drawn_closed_and_is_kept_for_their_note(self):
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Read it"]}, actor="agent")
        self.store.set_status("t/q", "done", actor="human")
        self.open_board("#view=done&task=" + self.store.get("t/q")["id"], task=None, ready="!!document.querySelector('.note textarea')")
        self.assertEqual(self.js("document.querySelector('.files-sec').getClientRects().length"), 0)
        self.js("(() => { const n = document.querySelector('.note textarea'); n.focus(); n.value = 'My words'; n.dispatchEvent(new Event('input')); return 1; })()")
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Read it", "And the plan"]}, actor="agent", reopen=True)
        new = self.put("the plan", 1, "t/q")
        self.until(self.tab, "[...document.querySelectorAll('.frow')].some(x => x.offsetParent)")
        self.assertEqual(self.links(""), [new])

    def test_a_question_that_asks_for_a_file_shows_a_failed_upload_at_its_own_box(self):
        self.srv.app.max_upload = 10
        self.ask(upload=True)
        self.js("""(() => { const i = document.querySelector('.steps .attach input[type=file]'), d = new DataTransfer();
          d.items.add(new File(['x'.repeat(50)], 'big.txt')); i.files = d.files; i.dispatchEvent(new Event('change')); return 1; })()""")
        self.until(self.tab, "!!document.querySelector('.uprow .err')")
        self.assertTrue(self.js("!!document.querySelector('.steps .uprow .err') && !document.querySelector('.files-sec .uprow')"))

    def test_the_approve_buttons_wait_when_a_file_moves_them(self):
        self.open_board()
        self.js("window.off = null; new MutationObserver((m, o) => { if (document.querySelector('.steps .frow')) { o.disconnect(); setTimeout(() => {"
                " const b = [...document.querySelectorAll('li.approve-step button')].find(b => b.textContent === 'Approve as written'); off = b.disabled; b.click(); }, 100); } })"
                ".observe(document.body, { childList: true, subtree: true }); 1")
        self.put("one", 1)
        self.until(self.tab, "off !== null")
        self.assertIs(self.js("off"), True)
        self.assertIsNone(self.decision())
        self.until(self.tab, "[...document.querySelectorAll('li.approve-step button')].some(b => b.textContent === 'Approve as written' && !b.disabled)")

    OFF = "[...document.querySelectorAll('li.approve-step .ap-actions button')].filter(b => b.textContent === 'Approve as written').every(b => b.disabled)"

    def upload(self, name="mine.png", size=(600, 400), step=0):
        """The person chooses a file at a step, as with Attach file."""
        import base64
        from test_peek_e2e import png
        self.js("""(() => { const i = document.querySelector('.steps .attach[data-step="%d"] input[type=file]'), d = new DataTransfer();
          d.items.add(new File([Uint8Array.from(atob('%s'), c => c.charCodeAt(0))], '%s', { type: 'image/png', lastModified: 1 })); i.files = d.files; i.dispatchEvent(new Event('change')); return 1; })()"""
                % (step, base64.b64encode(png(*size)).decode(), name))

    def watch_moves(self, top="ol.steps"):
        """Every time Approve is somewhere else on the page: can it be pressed there? Looked at as soon as the page has changed."""
        self.js("""(() => { const b = () => document.querySelector('li.approve-step .ap-actions'), at = () => Math.round(b().getBoundingClientRect().top - document.querySelector('%s').getBoundingClientRect().top);
          window.was = at(); window.moves = []; new MutationObserver(() => { const now = at(); if (Math.abs(now - was) > 4) { moves.push([now - was, %s]); was = now; } })
          .observe(document.querySelector('main') || document.body, { childList: true, subtree: true }); return 1; })()""" % (top, self.OFF))

    def test_the_approve_buttons_wait_when_their_own_file_on_a_step_above_moves_them(self):
        self.make(steps=[{"text": "Send the picture", "upload": True}, self.step()])
        self.open_board()
        self.tab.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        self.js("new Promise(r => setTimeout(() => r(true), 300))")
        self.assertFalse(self.js(self.OFF))
        self.watch_moves()
        self.upload()
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        moves = self.js("moves")
        self.assertTrue(any(by > 150 for by, off in moves), moves)
        self.assertTrue(all(off for by, off in moves), moves)
        self.click("Approve as written")
        self.assertIsNone(self.decision())
        self.assertEqual(self.state(), "", "the agent did not change their files")
        self.until(self.tab, "!(%s)" % self.OFF)
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")

    def test_the_buttons_wait_when_the_agent_changes_what_stands_above_them(self):
        up, q = {"text": "Send the picture", "upload": True, "label": "The front of the shop"}, {"text": "Which one?", "choices": ["A", "B"]}
        long = "Send the picture of the shop. " * 12
        cases = {"longer": dict(steps=[dict(up, text=long), self.step(), q]),
                 "no file asked for": dict(steps=[{"text": "Send the picture"}, self.step(), q]),
                 "the why": dict(steps=[up, self.step(), q], why=long),
                 "a step more": dict(steps=["Look at it first", up, self.step(), q])}
        for name, change in cases.items():
            with self.subTest(name):
                self.make(steps=[up, self.step(), q], why="")
                self.open_board()
                self.tab.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
                self.js("new Promise(r => setTimeout(() => r(true), 300))")
                self.assertTrue(self.js("!(%s) && %s" % (self.OFF, self.LIVE)))
                self.watch_moves(".card")
                self.make(**dict(dict(why=""), **change))
                self.js("document.dispatchEvent(new Event('visibilitychange')); 1")
                self.until(self.tab, "moves.length > 0")
                self.assertTrue(all(off for by, off in self.js("moves")), self.js("moves"))
                self.assertFalse(self.js(self.LIVE), "the answers below moved too")
                self.click("Approve as written")
                self.assertIsNone(self.decision())
                self.until(self.tab, "!(%s) && %s" % (self.OFF, self.LIVE))

    def test_the_buttons_do_not_wait_when_what_changed_moves_nothing(self):
        self.make(steps=["Read the brief", self.step()], minutes=5)
        self.open_board()
        self.js("document.fonts.ready.then(() => new Promise(r => setTimeout(() => r(true), 300)))")
        self.js("window.card = document.querySelector('.card'); window.waited = false; new MutationObserver(() => { waited = waited || %s; }).observe(document.body, { childList: true, subtree: true, attributes: true }); 1" % self.OFF)
        self.make(steps=["Read the brief", self.step()], minutes=6)
        self.js("document.dispatchEvent(new Event('visibilitychange')); 1")
        self.until(self.tab, "!card.isConnected")
        self.js("new Promise(r => setTimeout(() => r(true), 200))")
        self.assertIs(self.js("waited"), False)

    def test_the_buttons_wait_when_a_card_that_was_kept_while_he_typed_is_drawn_again(self):
        self.make(steps=["Read it", self.step()])
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('.note textarea').focus(); 1")
        self.make(steps=["Read it all, from the first page to the last. " * 12, self.step()])
        self.put("seen", None, name="seen.pdf")                   # once it shows, the page has read the change as well
        self.until(self.tab, "!!document.querySelector('.files-sec .frow')")
        self.assertFalse(self.js("/from the first page/.test(document.querySelector('.steps').textContent)"))
        self.js("new Promise(r => setTimeout(() => r(true), 1700))")
        self.watch_moves(".card")
        self.js("document.activeElement.blur(); document.dispatchEvent(new Event('visibilitychange')); 1")
        self.until(self.tab, "/from the first page/.test(document.querySelector('.steps').textContent)")
        self.assertTrue(self.js("moves.length > 0"))
        self.assertTrue(all(off for by, off in self.js("moves")), self.js("moves"))

    def while_uploading(self, before, after, step=0):
        """He chooses a file at `step`; while it is on its way the agent changes the steps. Returns the file as stored, or None."""
        gate, ingest = threading.Event(), type(self.store).ingest
        self.addCleanup(gate.set)

        def slow(s, ref, reader, **kw):
            real = reader.read

            def read(n):
                gate.wait(20)
                return real(n)
            if kw.get("direction") == "founder":
                reader.read = read
            return ingest(s, ref, reader, **kw)
        with mock.patch.object(type(self.store), "ingest", slow):
            self.make(steps=before)
            self.open_board(ready="!!document.querySelector('.steps .attach input[type=file]')")
            self.upload(step=step)
            self.until(self.tab, "!!document.querySelector('.uprow')")
            time.sleep(.5)                                        # the board has looked at the step as the file set out
            self.make(steps=after)
            gate.set()
            self.until(self.tab, "!document.querySelector('.uprow progress')")
        return next((f for f in self.store.get("t/mail")["files"] if f["direction"] == "founder"), None)

    def test_a_file_goes_to_the_step_it_was_chosen_for_when_the_agent_moves_it_meanwhile(self):
        front, back = ({"text": "Send a picture", "upload": True, "label": x} for x in ("The front", "The back"))
        for name, before, after, at, to in (
                ("a step more", [front], ["Look at it first", front], 0, 1),
                ("another file asked for above", [front], [back, front], 0, 1),
                ("the two change places", [front, back], [back, front], 0, 1),
                ("one less", ["Look at it first", front], [front], 1, 0),
                ("two the same", ["Shop A", front, "Shop B", front], ["Shop A", front, "Shop B", front], 3, 3),
                ("two the same change places: refused", ["For Martin", front, "For Marvin", front], ["For Marvin", front, "For Martin", front], 1, None),
                ("two the same under other names: refused", ["For Martin", front, "For Marvin", front], ["For Marvin", front, "For Ann", front], 1, None),
                ("another link on it: refused", [front], [back, dict(front, link="https://example.com/")], 0, None)):
            with self.subTest(name):
                for f in self.store.get("t/mail")["files"]:
                    self.store.remove_file(f["id"], actor="founder")
                f = self.while_uploading(before, after, at)
                self.assertEqual(f and f["step_index"], to)
                if to is None:
                    continue
                self.until(self.tab, "!!document.querySelector('.steps .attach[data-step=\"%d\"] .frow')" % to)

    def test_a_file_that_is_there_already_goes_along_with_its_step(self):
        front, back = ({"text": "Send a picture", "upload": True, "label": x} for x in ("The front", "The back"))
        self.make(steps=["Read it", front, back])
        self.open_board(ready="!!document.querySelector('.steps .attach input[type=file]')")
        self.upload(step=1)
        self.until(self.tab, "!!document.querySelector('.steps .attach[data-step=\"1\"] .frow')")
        self.make(steps=["Look first", "Read it", back, front])
        self.until(self.tab, "document.querySelectorAll('.steps > li').length === 4")
        self.assertEqual(self.js("[...document.querySelectorAll('.attach')].filter(z => z.querySelector('.frow')).map(z => z.dataset.step)"), ["3"])
        # while they are in the note, the card stays as it was drawn, and so does the file on it: at the step they gave it for
        self.js("document.querySelector('.note textarea').focus(); true")
        self.make(steps=[front, "Look first", "Read it", back])
        self.put("seen", None, name="seen.pdf")                   # once it shows, the page has read the change as well
        self.until(self.tab, "!!document.querySelector('.files-sec .frow')")
        self.assertEqual(self.store.get("t/mail")["files"][0]["step_index"], 0)
        self.assertEqual(self.js("document.querySelectorAll('.steps .frow').length"), 1)
        self.assertIn("The front", self.js("document.querySelector('.steps .frow').closest('.attach').textContent"))
        self.assertEqual(self.js("document.querySelectorAll('.files-sec .frow').length"), 1)
        # the step in other words, at another place: this card cannot tell where it is, so its file is under Files and not at another step
        self.make(steps=["Look first", "Read this", dict(back, text="Please send a picture"), dict(front, text="Please, send a picture"), "Tell me"])
        self.until(self.tab, "document.querySelectorAll('.files-sec .frow').length === 2")
        self.assertEqual(self.store.get("t/mail")["files"][0]["step_index"], 3)
        self.assertEqual(self.js("document.querySelectorAll('.steps .frow').length"), 0)

    def test_a_second_file_shows_at_the_step_it_was_chosen_at_on_a_card_that_was_kept(self):
        gate, post = threading.Event(), server.Handler.do_POST
        self.addCleanup(gate.set)

        def slow(h):
            if "/upload" in h.path:
                gate.wait(20)
            return post(h)
        front, back = ({"text": "Send a picture", "upload": True, "label": x} for x in ("The front", "The back"))
        with mock.patch.object(server.Handler, "do_POST", slow):
            self.make(steps=[front, back])
            self.open_board(ready="!!document.querySelector('.steps .attach input[type=file]')")
            self.upload("one.png")
            self.until(self.tab, "!!document.querySelector('.uprow')")
            self.make(steps=["Read it first", front, back])
            self.put("seen", None, name="seen.pdf")               # once it shows, the page has read the change as well
            self.until(self.tab, "!!document.querySelector('.files-sec .frow')")
            self.upload("two.png")
            self.until(self.tab, "document.querySelectorAll('.uprow').length === 2")
            self.assertEqual(self.js("[...document.querySelectorAll('.uprow')].map(x => x.closest('.attach').dataset.step)"), ["0", "0"])
            gate.set()
            self.until(self.tab, "document.querySelectorAll('.steps .attach[data-step=\"1\"] .frow').length === 2")

    def test_another_file_of_the_same_name_does_not_take_a_refusal_away(self):
        front, back = ({"text": "Send a picture", "upload": True, "label": x} for x in ("The front", "The back"))
        self.assertIsNone(self.while_uploading([front, back], [back]))
        self.until(self.tab, "!!document.querySelector('.files-sec .uprow .err')")
        self.upload(size=(40, 40))
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        self.assertTrue(self.js("!!document.querySelector('.files-sec .uprow .err')"))

    def test_the_buttons_wait_when_a_notice_comes_above_them_after_the_board_was_asked(self):
        gate, post = threading.Event(), server.Handler.do_POST
        self.addCleanup(gate.set)

        def slow(h):
            if h.path.endswith("/was-sent"):
                gate.wait(20)
            return post(h)
        ann, sam = self.step(text="Mail to Ann", value="Hi Ann", to="ann@example.com"), self.step()
        with mock.patch.object(server.Handler, "do_POST", slow):
            self.make(steps=[ann, sam])
            self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
            self.js("(() => { const t = document.querySelector('.ap-text'); t.value = 'My own words'; t.dispatchEvent(new Event('input', { bubbles: true })); return 1; })()")
            self.make(steps=[sam])
            self.js("location.reload(); 1")
            self.until(self.tab, "document.querySelectorAll('li.approve-step').length === 1 && !!document.querySelector('.step-gone[hidden]') && !(%s)" % self.OFF)
            self.watch_moves(".card")
            gate.set()
            self.until(self.tab, "!!document.querySelector('.step-gone:not([hidden])')")
            self.assertTrue(self.js(self.OFF))
            self.until(self.tab, "!(%s)" % self.OFF)

    def test_the_buttons_wait_when_the_page_gets_shorter_and_scrolls_back(self):
        self.make(steps=[self.step()] + ["Then read this, all of it. " * 30] * 12)
        self.open_board()
        self.tab.call("Emulation.setDeviceMetricsOverride", width=1280, height=1100, deviceScaleFactor=1, mobile=False)
        self.js("document.fonts.ready.then(() => new Promise(r => setTimeout(() => r(true), 300)))")
        self.js("document.querySelector('.ap-actions').scrollIntoView({ block: 'start' }); window.y0 = document.querySelector('.ap-actions').getBoundingClientRect().top; 1")
        self.make(steps=[self.step()])
        self.js("document.dispatchEvent(new Event('visibilitychange')); window.off = null; new MutationObserver(() => { if (off === null && document.querySelectorAll('.steps > li').length === 1) off = %s; })"
                ".observe(document.body, { childList: true, subtree: true }); 1" % self.OFF)
        self.until(self.tab, "off !== null")
        self.assertGreater(self.js("Math.abs(document.querySelector('.ap-actions').getBoundingClientRect().top - y0)"), 4)
        self.assertIs(self.js("off"), True)

    def test_a_file_whose_step_is_gone_is_refused_with_clear_words(self):
        front, back = ({"text": "Send a picture", "upload": True, "label": x} for x in ("The front", "The back"))
        for name, after in (("another in its place", [back]), ("gone", ["Read it"]), ("no steps", [])):
            with self.subTest(name):
                self.assertIsNone(self.while_uploading([front], after))
                self.until(self.tab, "!!document.querySelector('.files-sec .uprow .err')")      # on the card as it is now
                self.assertIn("the agent changed or took away the step you chose it for", self.js("document.querySelector('.uprow .err').textContent"))
                self.assertFalse(self.js("!!document.querySelector('.steps .uprow')"))
                if name == "another in its place":                # the same file at a step that is there: nothing is left to say
                    self.upload()
                    self.until(self.tab, "!!document.querySelector('.steps .frow') && !document.querySelector('.uprow')")
                    self.store.remove_file(self.store.get("t/mail")["files"][0]["id"], actor="founder")

    def test_their_own_file_does_not_end_their_approval(self):
        self.make(steps=[{"text": "Send the picture", "upload": True}, self.step()])
        self.open_board()
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        said = self.state()
        self.upload()
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        self.assertEqual(self.js("document.querySelector('li.approve-step').dataset.mode"), "decided")
        self.assertEqual(self.state(), said)
        self.assertEqual(self.decision()["decision"], "as_written")

    def test_the_answers_and_the_approve_buttons_wait_when_an_upload_row_above_goes_or_fails(self):
        self.srv.app.max_upload = 10
        self.make(steps=[{"text": "Send the picture", "upload": True}, self.step(), {"text": "Which one?", "choices": ["A", "B"]}])
        self.open_board()
        self.watch_moves()
        self.upload()
        self.until(self.tab, "!!document.querySelector('.uprow .err')")
        self.assertTrue(self.js(self.OFF))
        self.assertFalse(self.js(self.LIVE))
        self.until(self.tab, "!(%s) && %s" % (self.OFF, self.LIVE))
        self.js("[...document.querySelectorAll('.uprow button')].find(b => b.textContent === 'Dismiss').click(); 1")
        self.assertTrue(self.js(self.OFF))
        self.assertFalse(self.js(self.LIVE))
        self.assertTrue(all(off for by, off in self.js("moves")), self.js("moves"))
        self.until(self.tab, "!(%s) && %s" % (self.OFF, self.LIVE))

    def test_the_approve_buttons_wait_when_an_upload_goes_whose_step_the_agent_changed_meanwhile(self):
        gate, post = threading.Event(), server.Handler.do_POST

        def slow(h):
            if "/upload" in h.path:
                gate.wait(20)
            return post(h)
        for steps, how in (([{"text": "Send the photo, please", "upload": True}, self.step()], "Cancel"),
                           (["Look at it first", {"text": "Send the picture", "upload": True}, self.step()], "Cancel"),
                           (["Look at it", {"text": "Send the picture", "upload": True}, self.step()], "done")):
            with self.subTest(steps=len(steps), how=how), mock.patch.object(server.Handler, "do_POST", slow):
                gate.clear()
                self.addCleanup(gate.set)
                self.make(steps=[{"text": "Send the picture", "upload": True}, self.step()], why="")
                self.open_board()
                self.upload()
                self.until(self.tab, "!!document.querySelector('.uprow')")
                self.make(steps=steps, why="Changed meanwhile")
                n = self.js("document.querySelectorAll('.files-sec .frow').length")
                self.put("%s %d %s" % (how, len(steps), steps[0]), None, name="%s%d.pdf" % (how, len(steps)))      # once it shows, the page has read the change as well
                self.until(self.tab, "document.querySelectorAll('.files-sec .frow').length > %d" % n)
                self.until(self.tab, "!(%s)" % self.OFF)
                self.watch_moves()
                if how == "Cancel":
                    self.js("[...document.querySelectorAll('.uprow button')].find(b => b.textContent === 'Cancel').click(); 1")
                    self.assertTrue(self.js(self.OFF))
                else:
                    gate.set()
                    self.until(self.tab, "!document.querySelector('.uprow') && moves.length > 0")
                    self.assertTrue(all(off for by, off in self.js("moves")), self.js("moves"))
                self.assertIsNone(self.decision())
                gate.set()

    def test_their_own_file_below_the_approve_buttons_lets_them_be(self):
        self.make(steps=[self.step(), {"text": "Send the picture", "upload": True}])
        self.open_board()
        self.js("window.waited = false; new MutationObserver(() => { waited = waited || %s; }).observe(document.body, { childList: true, subtree: true, attributes: true }); 1" % self.OFF)
        self.upload(step=1)
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        self.js("new Promise(r => setTimeout(() => r(true), 200))")
        self.assertIs(self.js("waited"), False)

    def test_with_the_keyboard_on_a_button_their_own_file_leaves_them_there(self):
        self.make(steps=[{"text": "Send the picture", "upload": True}, self.step()])
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js("document.querySelector('li.approve-step .btn.primary').focus({ focusVisible: true }); 1")
        self.upload()
        self.until(self.tab, "!!document.querySelector('.steps .frow')")
        self.assertTrue(self.js("document.activeElement.matches('li.approve-step .btn.primary:focus-visible') && !document.activeElement.disabled"))
        self.assertTrue(self.js("[...document.querySelectorAll('li.approve-step .ap-actions button')].find(b => b.textContent === 'Do not send').disabled"), "the others wait")

    def test_a_picture_that_loads_late_moves_nothing(self):
        from test_peek_e2e import png                          # it uses this module itself
        gate, get = threading.Event(), server.Handler.do_GET

        def slow(h):
            if h.path.endswith("/view"):
                gate.wait(20)
            return get(h)
        f = self.tmp / "plan.png"
        f.write_bytes(png(600, 400))
        self.store.attach_path("t/mail", str(f), step_index=1, by="a")
        top = "Math.round(document.querySelector('li.approve-step .ap-actions').getBoundingClientRect().top - document.querySelector('.fimg').getBoundingClientRect().top)"
        with mock.patch.object(server.Handler, "do_GET", slow):
            self.addCleanup(gate.set)
            self.open_board(ready="!!document.querySelector('li.approve-step .fimg img')")
            self.js("document.fonts.ready.then(() => new Promise(r => setTimeout(() => r(true), 300)))")
            before = self.js(top)
            self.js("document.querySelector('.fimg img').scrollIntoView(); 1")
            gate.set()
            self.until(self.tab, "document.querySelector('.fimg img').naturalWidth === 600")
            self.assertAlmostEqual(self.js(top), before, delta=2)

    def test_another_file_leaves_the_rows_that_are_there_alone(self):
        self.put("one", 1)
        self.open_board()
        self.js("window.row = document.querySelector('li.approve-step .frow'); row.querySelector('a').focus(); window.went = 0;"
                "new MutationObserver(l => l.forEach(m => m.removedNodes.forEach(n => { if (n === row) went++; }))).observe(document.body, { childList: true, subtree: true }); 1")
        self.put("two", 1, name="terms.pdf")
        self.until(self.tab, "document.querySelectorAll('li.approve-step .frow').length === 2")
        self.assertTrue(self.js("row.isConnected && went === 0 && row.contains(document.activeElement)"))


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
