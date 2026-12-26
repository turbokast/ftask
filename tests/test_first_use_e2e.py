"""A new user's phone, in a real headless Chrome: signing out, a number to ring, large text, and what "needs you" counts."""
import json
import unittest

import helpers  # noqa: F401
from chromecase import CHROME
from test_board_page_e2e import CardCase


@unittest.skipUnless(CHROME, "Chrome is not installed")
class FirstUseTests(CardCase):
    def board(self, **extra):
        self.store.upsert({"project": "Highfield Joinery & Restoration", "title": "Ring the insurer about the van", "key": "t/a", "kind": "call",
                           "steps": [{"text": "Ring them", "link": "tel:+441632960123"},
                                     {"text": "Approve this email", "value": "Hello Sam", "approve": True, "to": "sam@example.com"}], **extra}, actor="t/agent")

    def open(self, frag, width=390, height=844):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=True)
        token = self.srv.app.sessions.create()
        tab.call("Runtime.enable")
        tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}/static-none")
        self.until(tab, "location.port === '%d' && document.readyState === 'complete'" % self.srv.server_address[1])
        self.ev(tab, f"localStorage.setItem('ftask_session', {json.dumps(token)}); true")
        tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}/{frag}")
        self.until(tab, "document.readyState === 'complete' && !!document.querySelector('.row, .card')")
        return tab, token

    def test_sign_out_ends_the_session_and_leaves_nothing_behind(self):
        self.board()
        tab, token = self.open("#task=t/a")
        self.until(tab, "!!document.querySelector('.ap-text')")
        self.ev(tab, "localStorage.setItem('ftask-ask-new', 'half an ask'); const t = document.querySelector('.ap-text'); t.value = 'My edit'; t.dispatchEvent(new Event('input')); true")
        self.assertIn("My edit", self.ev(tab, "sessionStorage.getItem('ftask_drafts')"))
        self.ev(tab, "window.confirm = () => false; document.getElementById('sign-out').click(); true")
        self.assertTrue(self.srv.app.sessions.valid(token))                      # they thought better of it
        self.ev(tab, "window.confirm = () => true; document.getElementById('sign-out').click(); true")
        self.until(tab, "!!document.getElementById('signin') && document.getElementById('signin').open")
        self.assertFalse(self.srv.app.sessions.valid(token))
        self.assertEqual(self.ev(tab, "[sessionStorage.getItem('ftask_drafts'), localStorage.getItem('ftask_session'), localStorage.getItem('ftask-ask-new')]"), [None, None, None])
        self.assertNotIn("Ring the insurer", self.ev(tab, "document.body.innerText"))

    def test_sign_out_forgets_an_edit_that_waits_for_undo(self):
        self.board()
        tab, _ = self.open("#task=t/a")
        self.until(tab, "!!document.querySelector('.ap-text')")
        self.ev(tab, "const t = document.querySelector('.ap-text'); t.value = 'My edit'; t.dispatchEvent(new Event('input')); true")
        self.store.set_approval("t/a", 1, "as_written")      # on another device
        self.until(tab, "(sessionStorage.getItem('ftask_put_by') || '').includes('My edit')")
        self.ev(tab, "sessionStorage.setItem('ftask_words_back', '[\"x:1\"]'); sessionStorage.setItem('ftask_last_own', '{}'); window.confirm = () => true; document.getElementById('sign-out').click(); true")
        self.until(tab, "!!document.getElementById('signin') && document.getElementById('signin').open")
        self.assertEqual(self.ev(tab, "[sessionStorage.getItem('ftask_put_by'), sessionStorage.getItem('ftask_words_back'), sessionStorage.getItem('ftask_last_own')]"), [None, None, None])

    def test_sign_out_asks_when_only_an_ask_is_half_typed(self):
        self.board()
        tab, token = self.open("")
        self.ev(tab, "localStorage.setItem('ftask-ask-new', 'half an ask'); window.confirm = () => { window.asked = 1; return false; }; document.getElementById('sign-out').click(); true")
        self.assertEqual(self.ev(tab, "[window.asked, localStorage.getItem('ftask-ask-new')]"), [1, "half an ask"])
        self.assertTrue(self.srv.app.sessions.valid(token))

    def test_undo_brings_an_approved_edit_back_after_leaving_the_task(self):
        self.board()
        self.store.set_approval("t/a", 1, "changed", "Hello Mr Sam")
        tab, _ = self.open("#task=t/a")
        self.until(tab, "!!document.querySelector('.ap-text')")
        self.ev(tab, "[...document.querySelectorAll('.approve-step button')].find(b => b.textContent === 'Undo').click(); true")
        self.until(tab, "document.querySelector('.ap-text').value === 'Hello Mr Sam' && !document.querySelector('.ap-text').readOnly")
        self.assertIn("Hello Mr Sam", self.ev(tab, "sessionStorage.getItem('ftask_drafts')"))

    def test_a_number_is_shown_as_one_and_opens_no_tab(self):
        self.board()
        tab, _ = self.open("#task=t/a")
        self.assertEqual(self.ev(tab, "(() => { const a = document.querySelector('.step-link a'); return [a.textContent, a.getAttribute('href'), a.target]; })()"),
                         ["Call +441632960123", "tel:+441632960123", ""])

    def test_a_link_to_a_page_of_the_board_has_its_name_and_opens_here(self):
        self.store.upsert({"project": "Web", "title": "Look at your asks", "key": "t/own", "steps": [{"text": "Open it", "link": "/x/ask"}]}, actor="t/agent")
        tab, _ = self.open("#task=t/own")
        self.assertEqual(self.ev(tab, "(() => { const a = document.querySelector('.step-link a'); return [a.textContent, a.getAttribute('href'), a.target]; })()"),
                         ["Open Ask", "/x/ask", ""])
        self.ev(tab, "document.querySelector('.step-link a').click(); true")
        self.until(tab, "location.pathname === '/x/ask' && !!document.querySelector('textarea[name=text]')")

    def test_large_text_on_a_small_phone_cuts_nothing_off(self):
        self.board()
        tab, _ = self.open("#task=t/a", width=320, height=568)
        self.ev(tab, "document.documentElement.style.fontSize = '150%'; true")
        self.until(tab, "document.documentElement.scrollWidth <= innerWidth")
        cut = self.ev(tab, "[...document.querySelectorAll('.pager button, .pager a, .card .actions .btn')].filter(e => e.offsetParent && (e.getBoundingClientRect().right > innerWidth + 1 || e.getBoundingClientRect().left < 0)).map(e => e.textContent)")
        self.assertEqual(cut, [])

    def test_a_done_for_you_card_is_not_counted_as_needing_you(self):
        self.store.upsert({"project": "Web", "title": "Done for you: smaller pictures", "key": "t/n", "kind": "notice", "why": "x"}, actor="t/agent")
        tab, _ = self.open("", width=1400, height=900)
        self.until(tab, "document.getElementById('de-big').textContent === 'Nothing needs you'")
        self.board()
        self.until(tab, "document.getElementById('de-big').textContent === '1 thing needs you'")

    def test_a_done_for_you_card_stays_while_it_is_read(self):
        self.store.upsert({"project": "Web", "title": "Done for you: smaller pictures", "key": "t/n", "kind": "notice", "why": "x"}, actor="t/agent")
        self.board()
        tab, _ = self.open("")
        self.ev(tab, "[...document.querySelectorAll('.row a')].find(a => a.textContent.includes('Done for you')).click(); true")
        title = "(document.querySelector('.card h3') || {}).textContent"
        self.until(tab, title + " === 'Done for you: smaller pictures'")
        self.store.upsert({"project": "Web", "title": "Another one", "key": "t/b"}, actor="t/agent")      # the list is read again
        self.until(tab, "document.querySelector('.pager .pos').textContent === '1 of 3'")
        self.assertEqual(self.ev(tab, title), "Done for you: smaller pictures")
        self.ev(tab, "[...document.querySelectorAll('.card button')].find(b => b.textContent === 'Undo this').click(); true")
        self.until(tab, "[...document.querySelectorAll('.card button')].some(b => b.textContent === 'Undo asked')")
        self.ev(tab, "location.hash = '#view=todo'; true")
        self.until(tab, "document.querySelectorAll('.row').length === 2")         # read: gone from To do, it is in Done

    def test_the_waiting_list_says_what_each_task_waits_for(self):
        self.store.upsert({"project": "Shop", "title": "The review", "key": "t/w", "waiting_on": "the marketplace (3 to 5 days)"}, actor="t/agent")
        tab, _ = self.open("#view=waiting")
        self.until(tab, "document.querySelector('.row').innerText.includes('Waiting on the marketplace (3 to 5 days)')")


if __name__ == "__main__":
    unittest.main()
