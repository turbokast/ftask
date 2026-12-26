"""Status marks on the human's chat messages: Sent, Delivered (the push hook), Seen (an agent ran `ftask show`), Answered (a reply or
handled)."""
import contextlib
import io
import json
import os
import sqlite3

from helpers import ROOT, TempDbCase
from ftask import ask, cli, yours
from ftask import store as st
import test_chat

KEY = "acme/chat/marks"
CHAT_KEY = test_chat.KEY


class StatusStoreTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "Chat", "title": "Marks", "key": KEY}, actor="chat/claude")

    def status(self, i=-1):
        return [m for m in self.s.get(KEY)["thread"] if m["kind"] == "message"][i]["status"]

    def test_a_new_message_is_only_sent(self):
        self.s.add_message(KEY, "hello", actor="founder")
        self.assertEqual(self.status(), {"delivered": None, "seen": None, "answered": None})

    def test_delivery_held_then_pushed_and_never_downgraded(self):
        seq = self.s.add_message(KEY, "hello", actor="founder")["seq"]
        self.s.record_delivery(KEY, "held", seq)
        self.assertEqual(self.status()["delivered"]["how"], "held")
        self.s.record_delivery(KEY, "pushed", seq)
        self.assertEqual(self.status()["delivered"]["how"], "pushed")
        self.s.record_delivery(KEY, "held", seq)
        self.assertEqual(self.status()["delivered"]["how"], "pushed")

    def test_delivery_covers_only_messages_up_to_upto(self):
        first = self.s.add_message(KEY, "one", actor="founder")["seq"]
        self.s.add_message(KEY, "two", actor="founder")
        self.s.record_delivery(KEY, "pushed", first)
        self.assertEqual(self.status(0)["delivered"]["how"], "pushed")
        self.assertIsNone(self.status(1)["delivered"])

    def test_delivery_refuses_an_unknown_how(self):
        self.s.add_message(KEY, "hello", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.s.record_delivery(KEY, "teleported")

    def test_seen_once_per_new_message_and_never_by_the_founder_or_board(self):
        self.assertFalse(self.s.mark_seen(KEY, "ops/claude"))          # no message yet
        self.s.add_message(KEY, "hello", actor="founder")
        self.assertFalse(self.s.mark_seen(KEY, "founder"))
        self.assertFalse(self.s.mark_seen(KEY, "board/ask"))
        self.assertFalse(self.s.mark_seen(KEY, "tracker/script"))
        self.assertTrue(self.s.mark_seen(KEY, "ops/claude"))
        self.assertFalse(self.s.mark_seen(KEY, "ops/claude"))          # already seen
        self.assertTrue(self.status()["seen"])
        self.s.add_message(KEY, "and another", actor="founder")
        self.assertIsNone(self.status()["seen"])
        self.assertTrue(self.s.mark_seen(KEY, "ops/claude"))
        self.assertTrue(self.status(0)["seen"] and self.status(1)["seen"])

    def test_reply_and_handled_answer(self):
        self.s.add_message(KEY, "one", actor="founder")
        self.s.add_reply(KEY, "on it", actor="ops/claude")
        self.assertFalse(self.s.mark_seen(KEY, "ops/claude"))          # a reply after it already says the agent read it
        self.s.add_message(KEY, "two", actor="founder")
        self.assertTrue(self.status(0)["answered"])
        self.assertIsNone(self.status(1)["answered"])
        self.s.add_handled(KEY, "done that", actor="ops/claude")
        self.assertTrue(self.status(1)["answered"])
        self.assertTrue(self.s.mark_seen(KEY, "ops/claude"))           # the `handled` can be about the first: the second is read now
        self.assertFalse(self.s.mark_seen(KEY, "ops/claude"))

    @contextlib.contextmanager
    def as_session(self, name):
        token = st.AGENT_SESSION.set(name)
        try:
            yield
        finally:
            st.AGENT_SESSION.reset(token)

    def close(self, status="done", actor="ops/claude"):
        return self.s.set_status(KEY, status, actor=actor)

    def test_an_agent_does_not_close_over_a_message_it_has_not_read(self):
        """It read the first message, they wrote again, it answered or confirmed the first and closed the task: nothing listed the second."""
        for said in ("add_reply", "add_handled"):
            for how in ("done", "cancelled"):
                with self.subTest(said=said, how=how), self.as_session("one"):
                    self.s.add_message(KEY, "one", actor="founder")
                    self.s.mark_seen(KEY, "ops/claude")
                    self.s.add_message(KEY, "two", actor="founder")
                    getattr(self.s, said)(KEY, "about the first", actor="ops/claude")
                    with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                        self.close(how)
                    with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                        self.s.upsert({"project": "Chat", "title": "Marks", "key": KEY, "status": how}, actor="ops/claude")
                    self.assertEqual(self.s.get(KEY)["status"], "open")
                    self.assertTrue(self.s.mark_seen(KEY, "ops/claude"))       # read now, although an answer came after their message
                    self.assertFalse(self.s.mark_seen(KEY, "ops/claude"))
                    self.assertTrue(self.close(how)["changed"])
                    self.close("open")

    def test_a_confirmed_message_counts_as_read_and_a_later_one_does_not(self):
        with self.as_session("one"):
            self.s.add_message(KEY, "one", actor="founder")
            self.s.add_handled(KEY, "did it", actor="ops/claude")
            self.assertTrue(self.close()["changed"])                           # their only message, confirmed without `ftask show`
            self.close("open")
            self.s.add_message(KEY, "two", actor="founder")
            self.s.add_handled(KEY, "did it", actor="ops/claude")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.close()

    def moved(self):
        a = self.s.move_chat(KEY, {"key": "ask/0123456789ab", "project": "x", "title": "x"}, "0123456789ab")["ask"]
        return a["id"] if isinstance(a, dict) else a

    def test_an_answer_sent_on_to_the_ask_counts_for_the_chat_there(self):
        with self.as_session("one"):
            self.s.add_message(KEY, "one", actor="founder")
            a = self.moved()
            self.assertEqual(self.s.add_reply(KEY, "about one", actor="ops/claude")["task"]["id"], a)
            self.s.add_message(a, "two", actor="founder")
            self.s.add_handled(a, "did it", actor="ops/claude")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="ops/claude")
            self.assertTrue(self.s.mark_seen(a, "ops/claude"))
            self.assertTrue(self.s.set_status(a, "done", actor="ops/claude")["changed"])

    def test_an_answer_sent_on_before_any_message_does_not(self):
        with self.as_session("one"):
            self.s.add_reply(KEY, "the draft is ready", actor="ops/claude")
            a = self.moved()
            self.s.add_reply(KEY, "and sent", actor="ops/claude")
            self.s.add_message(a, "one", actor="founder")
            self.s.add_reply(a, "yes", actor="ops/claude")
            self.assertTrue(self.s.set_status(a, "done", actor="ops/claude")["changed"])

    def test_an_agent_known_only_by_its_by_can_read_and_then_close(self):
        def run(*a):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return cli.main(["--db", str(self.db), *a, "--by", "gem/x y"]), out.getvalue()
        for text in ("one", "two"):
            self.s.add_message(KEY, text, actor="founder")
            self.assertEqual(run("handled", KEY, "did it")[0], 0)
        code, said = run("done", KEY)
        self.assertNotEqual(code, 0)
        self.assertIn("ftask show %s --by='gem/x y'" % self.s.get(KEY)["id"], said)      # the way out works as it is written
        self.assertEqual(run("show", KEY)[0], 0)
        self.assertEqual(run("done", KEY)[0], 0)

    def test_a_refused_proposal_leaves_nothing_behind(self):
        look = lambda c: yours.propose(self.s, {"open_on": c}, "they asked", "ops/claude")                   # noqa: E731
        with self.as_session("one"):
            first = look("waiting")["task"]["id"]
            self.s.add_message(first, "one", actor="founder")
            self.s.mark_seen(first, "ops/claude")
            self.s.add_message(first, "two", actor="founder")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                look("done")
            self.assertEqual(len([t for t in self.s.list() if (t["key"] or "").startswith(yours.KEY)]), 1)
            self.assertEqual(yours.record(self.s)["ask"]["task"], first)
            self.s.mark_seen(first, "ops/claude")
            self.assertEqual(look("done")["replaced"], first)

    def test_a_message_that_was_answered_counts_as_read_and_a_later_one_does_not(self):
        with self.as_session("one"):
            self.s.add_message(KEY, "one", actor="founder")
            self.s.add_reply(KEY, "on it", actor="ops/claude")                 # answered from the push, without `ftask show`
            self.s.add_message(KEY, "two", actor="founder")
            self.s.add_handled(KEY, "did it", actor="ops/claude")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.close()
            self.assertTrue(self.s.mark_seen(KEY, "ops/claude"))
            self.assertTrue(self.close()["changed"])

    def test_what_an_agent_wrote_before_any_message_is_no_answer(self):
        with self.as_session("one"):
            self.s.add_reply(KEY, "the draft is ready", actor="ops/claude")
            self.close(actor="founder")
            self.s.add_handled(KEY, "sent it", actor="ops/claude")             # their close, confirmed: no message yet
            self.close("open", "founder")
            self.s.add_message(KEY, "one", actor="founder")
            self.s.add_handled(KEY, "did it", actor="ops/claude")
            self.assertTrue(self.close()["changed"])

    def test_who_is_never_refused(self):
        with self.as_session("one"):
            self.s.add_message(KEY, "one", actor="founder")
            self.s.mark_seen(KEY, "ops/claude")
            self.s.add_message(KEY, "two", actor="founder")
        for actor, session in (("founder", ""), ("cli", ""), ("board/ask", ""), ("tracker/script", "one"), ("ops/claude", "two")):
            with self.subTest(actor), self.as_session(session):                # the last: another session, that has read nothing
                self.assertTrue(self.close(actor=actor)["changed"])
                self.close("open", actor)

    def test_status_events_stay_out_of_the_thread_and_unread_count(self):
        seq = self.s.add_message(KEY, "hello", actor="founder")["seq"]
        self.s.record_delivery(KEY, "pushed", seq)
        self.s.mark_seen(KEY, "ops/claude")
        t = self.s.get(KEY)
        self.assertEqual([m["kind"] for m in t["thread"]], ["message"])
        self.assertEqual(t["unread_replies"], 0)

    def test_seen_does_not_keep_a_claim_alive(self):
        tid = self.s.get(KEY)["id"]
        self.s.add_message(KEY, "hello", actor="founder")
        c = sqlite3.connect(self.db)
        c.execute("UPDATE tasks SET claimed_by='ops/claude', claim_until='2000-01-01T00:00:00.000Z' WHERE id=?", (tid,))
        c.commit()
        self.s.mark_seen(KEY, "ops/claude")
        self.assertEqual(c.execute("SELECT claim_until FROM tasks WHERE id=?", (tid,)).fetchone()[0], "2000-01-01T00:00:00.000Z")
        c.close()

    def test_an_ask_route_counts_as_delivered(self):
        self.s.add_message(KEY, "hello", actor="founder")
        self.s.ask_route(KEY, "opened", "board/ask", seat="ops", session="s", pane="p")
        self.assertEqual(self.status()["delivered"]["how"], "opened")


class ShowMarksSeenTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "Chat", "title": "Marks", "key": KEY}, actor="chat/claude")
        self.s.add_message(KEY, "hello", actor="founder")

    def show(self, by=None):
        if by:
            os.environ["FTASK_BY"] = by
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["--db", self.db, "show", KEY]), 0)
        finally:
            os.environ.pop("FTASK_BY", None)

    def test_an_agent_reading_the_task_marks_it_seen(self):
        self.show("ops/claude")
        self.assertTrue(self.s.get(KEY)["thread"][0]["status"]["seen"])

    def test_a_person_at_a_terminal_does_not(self):
        self.show()
        self.assertIsNone(self.s.get(KEY)["thread"][0]["status"]["seen"])


class PageMarksTests(TempDbCase):
    def test_ask_page_marks(self):
        m = {"at": "2026-12-15T10:00:00.000Z", "status": {"delivered": None, "seen": None, "answered": None}}
        html = ask.marks(m)
        self.assertIn('aria-label="Your message: Sent"', html)
        self.assertEqual(html.count('class="mk on"'), 1)
        m["status"]["delivered"] = {"at": m["at"], "how": "held"}
        self.assertIn("Queued", ask.marks(m))
        self.assertIn('class="mk wait"', ask.marks(m))
        m["status"]["answered"] = m["at"]
        html = ask.marks(m)
        self.assertEqual(html.count('class="mk on"'), 4)   # answered implies delivered and seen
        self.assertIn("Sent, Delivered, Seen, Answered", html)

    def test_board_page_draws_the_marks_under_his_messages(self):
        ui = (ROOT / "ftask" / "ui.html").read_text()
        self.assertIn("function msgMarks(m)", ui)
        self.assertIn("you ? msgMarks(m) : null", ui)
        self.assertIn("marksSig(m)", ui)          # a new mark redraws the thread
        self.assertNotIn("\x15", ask.CSS)         # CSS escapes inside a Python string would break the symbols


class HideDoneForYouTests(TempDbCase):
    """Hide the 'Done for you' cards from To do; remembered on each device."""

    def test_to_do_has_a_hide_switch_for_done_for_you_cards(self):
        ui = (ROOT / "ftask" / "ui.html").read_text()
        self.assertIn('id="notice-hidden-btn"', ui)
        self.assertIn("localStorage.getItem('ftask_hide_notices') === '1'", ui)
        self.assertIn("function freshNotice(t) { return !hideNotices && freshNoticeAny(t); }", ui)
        self.assertIn("hidden (still in Done)", ui)
