"""Moving a task's chat to an ask from the card itself, in a real headless Chrome."""
import unittest

from ftask import ask
from test_board_page_e2e import CardCase

MOVE = "Move chat to Ask and mark done"


class MoveChatTests(CardCase):
    def chat(self, **kw):
        t = self.make(**kw)
        self.store.add_message(t["id"], "is the soup right")
        self.store.add_reply(t["id"], "yes it is", actor="agent")
        return t

    def test_one_press_opens_the_ask_with_the_chat_and_what_they_had_typed(self):
        t = self.chat()
        self.open(t["id"])
        self.type_in(".chat textarea", "and the wine list")
        self.press(self.button(MOVE))
        self.until(self.tab, "location.pathname.startsWith('/x/ask/') && document.querySelectorAll('.thread li').length === 3")
        self.assertIn("Carried on from the task The card, now done", self.js("document.querySelector('.ask').innerText"))
        self.assertEqual(self.store.get(t["id"])["status"], "done")
        self.press("document.querySelector('.ask .tip a')")               # and back: the task says where its chat went
        self.until(self.tab, "!!document.querySelector('.card .to-ask a')")
        self.assertIn("carries on in Ask", self.js("document.querySelector('.to-ask').innerText"))

    def test_nothing_can_be_typed_while_it_moves(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/to-ask')) { window.held = "
                                  "document.querySelector('.chat textarea').readOnly; throw new TypeError('no network'); } return f(u, o); };")
        self.type_in(".chat textarea", "keep me")
        self.press(self.button(MOVE))
        self.until(self.tab, "document.querySelector('.to-ask').innerText.includes('Not moved')")
        self.assertEqual(self.js("[window.held, document.querySelector('.chat textarea').readOnly, document.querySelector('.chat textarea').value]"), [True, False, "keep me"])

    def test_an_unanswered_question_is_asked_about_first(self):
        t = self.chat(steps=[{"text": "Which?", "choices": ["a", "b"]}])
        self.open(t["id"], script="window.confirm = m => { window.said = m; return false; };")
        self.press(self.button(MOVE))
        self.until(self.tab, "!!window.said")
        self.assertIn("Step 1 has no answer yet", self.js("window.said"))
        self.assertEqual(self.store.get(t["id"])["status"], "open")

    def test_no_button_without_a_message_and_it_comes_with_the_first(self):
        t = self.make()
        self.open(t["id"])
        hidden = "document.querySelector('.to-ask').hidden || !document.querySelector('.to-ask').offsetHeight"
        self.assertTrue(self.js(hidden))
        self.type_in(".chat textarea", "hello")
        self.press(self.button("Send", ".chat"))
        self.until(self.tab, "!(%s)" % hidden)

    def test_send_and_a_second_press_do_nothing_while_it_moves(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.posts = []; window.fetch = async (u, o) => { if (o && o.method === 'POST') { window.posts.push(String(u)); } "
                                  "if (String(u).endsWith('/to-ask')) await new Promise(r => { window.go = r; }); return f(u, o); };")
        self.type_in(".chat textarea", "only once")
        self.press(self.button(MOVE))
        self.until(self.tab, "!!window.go")
        self.js("document.querySelector('.chat .btn.primary').click(), document.querySelector('.chat textarea').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})), "
                "document.querySelector('.to-ask button').click(), 1")
        self.assertEqual(self.js("[posts.filter(u => /message|to-ask/.test(u)).length, document.querySelector('.chat .btn.primary').disabled]"), [1, True])
        self.js("window.go(), 1")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/') && document.querySelectorAll('.thread li').length === 3")
        self.assertEqual([m["text"] for m in self.store.get(t["id"])["thread"]], ["is the soup right", "yes it is"])

    def test_left_and_opened_again_while_it_moves_the_box_stays_shut(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/to-ask')) { await new Promise(r => { window.go = r; }); "
                                  "throw new TypeError('no network'); } return f(u, o); };")
        self.type_in(".chat textarea", "keep me")
        self.press(self.button(MOVE))
        self.until(self.tab, "!!window.go")
        self.js("location.hash = '', 1")
        self.until(self.tab, "!document.querySelector('.card .chat textarea')")
        self.js("location.hash = '#task=%s', 1" % t["id"])
        self.until(self.tab, "!!document.querySelector('.card .chat textarea')")
        self.assertEqual(self.js("[document.querySelector('.chat textarea').readOnly, document.querySelector('.chat .btn.primary').disabled]"), [True, True])
        self.js("window.go(), 1")
        self.until(self.tab, "!document.querySelector('.chat textarea').readOnly")
        self.assertEqual(self.js("[document.querySelector('.chat textarea').value, document.querySelector('.chat .btn.primary').disabled]"), ["keep me", False])

    def test_an_answer_that_was_lost_is_the_same_move_when_pressed_again(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.n = 0; window.fetch = async (u, o) => { const r = await f(u, o); if (String(u).endsWith('/to-ask') && !window.n++) "
                                  "throw new TypeError('no network'); return r; }; window.confirm = () => true;")
        self.type_in(".chat textarea", "only once")
        self.press(self.button(MOVE))
        self.until(self.tab, "document.querySelector('.to-ask').innerText.includes('Not moved') || !!document.querySelector('.to-ask a')")
        if self.js("!document.querySelector('.to-ask a')"):          # the board has not noticed yet: press again
            self.press(self.button(MOVE))
            self.until(self.tab, "location.pathname.startsWith('/x/ask/') || !!document.querySelector('.to-ask a')")
        asks = self.store.asks("ask/")
        self.assertEqual([[m["text"] for m in a["thread"]] for a in asks], [["is the soup right", "yes it is", "only once"]])

    def test_what_they_type_while_a_message_is_sending_is_all_that_is_left_in_the_box(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/message')) await new Promise(r => window.go = r); return f(u, o); };")
        self.type_in(".chat textarea", "first")
        self.js("document.querySelector('.chat .btn.primary').click(), 1")
        self.until(self.tab, "!!window.go")
        self.type_in(".chat textarea", " and second")
        self.js("window.go(), 1")
        self.until(self.tab, "document.querySelector('.chat textarea').value === 'and second'")
        self.assertEqual([m["text"] for m in self.store.get(t["id"])["thread"]][-1], "first")

    def test_words_put_in_the_place_of_those_being_sent_stay_whole(self):
        t = self.chat()
        self.open(t["id"], script="const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/message')) await new Promise(r => window.go = r); return f(u, o); };")
        self.type_in(".chat textarea", "yes")
        self.js("document.querySelector('.chat .btn.primary').click(), 1")
        self.until(self.tab, "!!window.go")
        self.js("document.querySelector('.chat textarea').select(), 1")
        self.tab.call("Input.insertText", text="yesterday was wrong")
        self.js("window.go(), 1")
        self.until(self.tab, "document.querySelector('.chat .save-state').innerText.match(/Sent|Saved/)")
        self.assertEqual(self.js("document.querySelector('.chat textarea').value"), "yesterday was wrong")

    def test_the_card_kept_after_another_tab_moved_the_chat_offers_the_words_beside_the_link(self):
        t = self.chat()
        self.open(t["id"])
        self.type_in(".chat textarea", "still typing")
        ask.from_task(self.store, t["id"], "0123456789ab")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.until(self.tab, "!document.querySelector('.card .chat textarea') && document.querySelector('.to-ask').innerText.includes('still typing')")
        self.assertIn("The chat carries on in Ask", self.js("document.querySelector('.left-note').textContent"))

    def test_words_typed_before_another_tab_moved_the_chat_go_along_unsent(self):
        t = self.chat()
        self.open(t["id"])
        self.type_in(".chat textarea", "still typing")
        a = ask.from_task(self.store, t["id"], "0123456789ab")["ask"]
        self.js("document.querySelector('.chat .btn.primary').click(), 1")       # refused, or the task has left the list already
        self.until(self.tab, "!document.querySelector('.card .chat textarea')")
        self.js("location.hash = '', 1")
        self.js("location.hash = '#task=%s', 1" % t["id"])
        self.until(self.tab, "!!document.querySelector('.to-ask a') && document.querySelector('.to-ask').innerText.includes('still typing')")
        self.press("document.querySelector('.to-ask a')")
        self.until(self.tab, "location.pathname === '/x/ask/%s' && (document.querySelector('form textarea') || {}).value === 'still typing'" % a)
        self.assertEqual(len(self.store.get(a)["thread"]), 2)


if __name__ == "__main__":
    unittest.main()
