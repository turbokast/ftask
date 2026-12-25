"""With a keyboard: the answer, the decision and the message leave the focus where they were, not at the top of the page (real headless Chrome)."""
import unittest

import helpers  # noqa: F401
from chromecase import CHROME
from test_approve_e2e import ApproveUiCase

AT = "(e => e === document.body ? 'body' : e.className + '|' + e.textContent.trim())(document.activeElement)"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class KeyboardFocusTests(ApproveUiCase):
    def make(self, **kw):
        return super().make(**{"steps": [{"text": "Which day?", "choices": ["Mon", "Tue"]}, self.step()], **kw})

    def key(self, key, text=""):
        code = {" ": "Space"}.get(key, key)
        vk = {" ": 32, "Enter": 13, "Tab": 9}[key]
        self.tab.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code, windowsVirtualKeyCode=vk, **({"text": text} if text else {}))
        self.tab.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code, windowsVirtualKeyCode=vk)

    def tab_to(self, text, sel="button"):
        for _ in range(40):
            self.key("Tab")
            if self.js("(e => e.matches('%s') && e.textContent.trim().startsWith('%s'))(document.activeElement)" % (sel, text)):
                return
        self.fail("no Tab stop for " + text)

    def settled(self):                                      # saved, and the list has come back after it
        self.until(self.tab, "!document.querySelector('[data-busy]') && !/Saving/.test(document.getElementById('detail-body').textContent)")
        self.js("new Promise(r => setTimeout(() => r(true), 300))")

    def test_an_answer_leaves_the_focus_on_the_option(self):
        self.open_board()
        self.tab_to("Tue")
        self.key(" ", " ")
        self.until(self.tab, AT + " === 'choice|Tue'")
        self.settled()
        self.assertEqual(self.js(AT), "choice|Tue")
        self.assertEqual(self.store.get("t/mail")["answers"][0], ["Tue"])

    def test_a_decision_leaves_the_focus_on_what_it_says_and_undo_on_the_question(self):
        self.open_board()
        self.tab_to("Approve as written")
        self.key("Enter", "\r")
        self.until(self.tab, AT + ".startsWith('ap-state ok|Approved as written')")
        self.settled()
        self.assertTrue(self.js(AT).startswith("ap-state ok|Approved as written"))
        self.key("Enter", "\r")                              # pressed twice by accident: nothing happens
        self.settled()
        self.assertEqual(self.decision()["decision"], "as_written")
        self.key("Tab")
        self.assertEqual(self.js("document.activeElement.textContent"), "Undo")
        self.key("Enter", "\r")
        self.until(self.tab, AT + " === 'q-text|Approve this email to Sam'")
        self.settled()
        self.assertEqual(self.js(AT), "q-text|Approve this email to Sam")

    def test_a_sent_message_leaves_the_focus_in_the_message_box(self):
        self.open_board()
        self.js("(() => { const b = document.querySelector('.chat textarea'); b.value = 'Which Sam?'; b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
        self.tab_to("Send")
        self.key("Enter", "\r")
        self.until(self.tab, "document.activeElement.matches('.chat textarea') && !document.activeElement.value")
        self.assertEqual(self.store.get("t/mail")["thread"][0]["text"], "Which Sam?")

    def test_after_a_mouse_click_the_focus_is_not_put_back(self):      # Space would press the option again instead of scrolling
        self.open_board()
        x, y = self.js("(() => { const b = document.querySelector('.choice'); b.scrollIntoView({ block: 'center' }); const r = b.getBoundingClientRect(); return [r.x + 9, r.y + 9]; })()")
        for kind in ("mousePressed", "mouseReleased"):
            self.tab.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
        self.until(self.tab, "document.querySelector('.choice').getAttribute('aria-pressed') === 'true'")
        self.settled()
        self.assertEqual(self.js(AT), "body")

    def test_the_agent_can_still_change_the_card_under_a_focus_the_page_put_back(self):
        self.open_board()
        self.tab_to("Tue")
        self.key(" ", " ")
        self.until(self.tab, AT + " === 'choice|Tue'")
        self.settled()
        self.make(title="Approve the reply to Sam")
        self.until(self.tab, "/reply to Sam/.test(document.querySelector('#detail-body h3').textContent)", timeout=20)
        self.assertEqual(self.js(AT), "choice|Tue")         # the step is as it was, so they are where they were
        self.make(steps=[{"text": "Which week?", "choices": ["Mon", "Tue"]}, self.step()])
        self.until(self.tab, "/Which week/.test(document.getElementById('detail-body').textContent)", timeout=20)
        self.assertTrue(self.js(AT).startswith("title|"))     # another question: never on an answer to it

    def slow_saves(self):
        self.js("(() => { const f = window.fetch; window.fetch = (p, o) => o && o.method === 'POST' ? new Promise(r => setTimeout(r, 500)).then(() => f(p, o)) : f(p, o); return true; })()")

    def test_a_refusal_leaves_the_focus_on_the_line_that_says_why(self):
        for button, press, steps in (("Tue", (" ", " "), [{"text": "Which day now?", "choices": ["Mon", "Tue"]}, self.step()]),
                                     ("Approve as written", ("Enter", "\r"), [{"text": "Which day now?", "choices": ["Mon", "Tue"]}, self.step(value="Another text")])):
            with self.subTest(button=button):
                self.open_board()
                self.tab_to(button)
                self.slow_saves()
                self.key(*press)
                self.make(steps=steps)
                self.until(self.tab, AT + ".includes('The agent changed this')", timeout=20)
                self.js("new Promise(r => setTimeout(() => r(true), 1500))")
                self.assertIn("The agent changed this", self.js(AT))
        self.assertEqual(self.store.get("t/mail")["answers"], {})

    def test_the_undo_button_keeps_the_focus_when_another_task_changes(self):
        self.open_board()
        self.tab_to("Approve as written")
        self.key("Enter", "\r")
        self.until(self.tab, AT + ".startsWith('ap-state ok')")
        self.settled()
        self.key("Tab")
        self.store.upsert({"project": "Z", "title": "Another one", "key": "z/z"}, actor="agent")
        self.until(self.tab, "document.body.textContent.includes('Another one')", timeout=20)
        self.assertEqual(self.js("document.activeElement.textContent"), "Undo")

    def test_after_undo_on_a_long_text_the_question_is_in_sight(self):
        self.make(steps=[{"text": "Which day?", "choices": ["Mon", "Tue"]}, self.step(value="A paragraph of the text.\n\n" * 60)])
        self.open_board()
        self.tab_to("Approve as written")
        self.key("Enter", "\r")
        self.until(self.tab, AT + ".startsWith('ap-state ok')")
        self.settled()
        self.key("Tab")
        self.key("Enter", "\r")
        self.until(self.tab, AT + ".startsWith('q-text|')")
        self.settled()
        self.assertTrue(self.js("(r => r.top >= 0 && r.bottom <= innerHeight)(document.activeElement.getBoundingClientRect())"))

    def test_undo_this_leaves_the_focus_on_the_task(self):
        self.store.upsert(
            {"project": "Web", "title": "Done for you: smaller pictures", "key": "t/n", "kind": "notice", "why": "x"}, actor="agent")
        self.open_board(query="#view=done&task=t/n", ready="[...document.querySelectorAll('button')].some(b => b.textContent === 'Undo this')")
        self.tab_to("Undo this")
        self.key("Enter", "\r")
        self.until(self.tab, AT + ".startsWith('title|')", timeout=20)
        self.settled()
        self.assertEqual(self.js(AT), "title|Done for you: smaller pictures")

    def test_an_empty_message_box_does_not_hold_the_agents_changes_back(self):
        self.open_board()
        self.js("(() => { const b = document.querySelector('.chat textarea'); b.value = 'Which Sam?'; b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()")
        self.tab_to("Send")
        self.key("Enter", "\r")
        self.until(self.tab, "document.activeElement.matches('.chat textarea') && !document.activeElement.value")
        self.make(title="Approve the reply to Sam Reid")
        self.until(self.tab, "/Sam Reid/.test(document.querySelector('#detail-body h3').textContent)", timeout=20)
        self.assertTrue(self.js("document.activeElement.matches('.chat textarea')"))

    def test_mark_done_has_the_focus_again_when_they_decide_not_to(self):
        self.open_board()
        self.js("window.confirm = () => { window.asked = 1; return false; }; true")
        self.tab_to("Mark done")
        self.key("Enter", "\r")
        self.until(self.tab, "window.asked === 1 && document.activeElement.textContent === 'Mark done'")
        self.assertEqual(self.store.get("t/mail")["status"], "open")

    def test_on_a_phone_mark_done_stands_still_while_the_task_comes_in(self):
        self.open_board()
        self.tab.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        self.tab.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "no-preference"}])
        seen = self.js("""(async () => { const c = document.querySelector('.card'), a = [...c.querySelectorAll('.actions')].pop(), out = [];
            c.classList.remove('arrive'); void c.offsetWidth; c.classList.add('arrive'); const running = c.getAnimations().filter(x => x.animationName).length;
            for (let i = 0; i < 8; i++) { out.push(Math.round(a.getBoundingClientRect().bottom)); await new Promise(r => setTimeout(r, 30)); }
            return [running, [...new Set(out)]]; })()""")
        self.assertEqual(seen, [1, [844]])

    def test_a_shortcut_works_while_a_hidden_box_has_the_focus(self):  # Safari leaves it on the passphrase box of the closed sign-in
        self.open_board(task="", ready="document.querySelectorAll('#list .row').length === 1")
        self.js("(() => { Object.defineProperty(document, 'activeElement', { configurable: true, get: () => document.getElementById('signin-pass') }); return true; })()")
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', { key: '?', bubbles: true })); true")
        self.assertTrue(self.js("document.getElementById('help').open"))


if __name__ == "__main__":
    unittest.main()
