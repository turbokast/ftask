"""A note added on air at the same moment as another write, the same note sent again after a restart, a file
sent for a closed task, a tick that does not say what it is about, a restart in streaming mode, and a label nobody can see."""
import json
import sqlite3
from unittest import mock

import helpers  # noqa: F401
from ftask import mcp, redact, server, store as st
from test_http import HttpTests

ONCE = "0123456789abcdef0123456789abcdef"


class SameMomentTests(HttpTests):
    def restart(self):
        with mock.patch.object(redact, "_REV_KEY", b"another run"):       # a new process starts with a key of its own
            app = server.App(self.db)
            app.sessions = self.srv.app.sessions
            self.srv.app, self.store = app, app.store
            return redact.step_rev(self.t["steps"][0])

    def add(self, note, once=ONCE):
        return self.post(f"/api/tasks/{self.t['id']}/note", {"note": note, "append": True, "once": once})[0]

    def note(self):
        return self.store.get(self.t["id"])["note"]

    def between(self, name, write):
        """`write` is done by another program just before the store's `name`."""
        real, hit = getattr(st.Store, name), []

        def late(s, *a, **kw):
            if not hit:
                hit.append(1)
                write()
            return real(s, *a, **kw)
        return mock.patch.object(st.Store, name, late)

    def test_words_added_on_air_do_not_replace_what_is_written_at_the_same_moment(self):
        self.store.set_note(self.t["id"], "A", actor="lane/x")
        with self.between("set_note", lambda: st.Store(self.db).set_note(self.t["id"], "A\nC", actor="lane/x")):
            self.assertEqual(self.add("B"), 200)
        self.assertEqual(self.note(), "A\nC\nB")

    def test_two_agents_adding_a_line_keep_both(self):
        self.store.set_note(self.t["id"], "A", actor="lane/x")
        with self.between("set_note", lambda: st.Store(self.db).add_to_note(self.t["id"], "C", actor="lane/y")):
            self.store.add_to_note(self.t["id"], "B", actor="lane/x")
        self.assertEqual(self.note(), "A\nC\nB")

    def test_an_agents_line_goes_in_the_thread_when_the_human_writes_the_note_first(self):
        with self.between("set_note", lambda: st.Store(self.db).set_note(self.t["id"], "Mine", actor="founder")):
            self.store.add_to_note(self.t["id"], "checked: 3 of 3", actor="lane/x")
        self.assertEqual(self.note(), "Mine")
        self.assertEqual([m["text"] for m in self.store.get(self.t["id"])["thread"]], ["checked: 3 of 3"])

    def test_the_same_words_sent_again_after_a_restart_are_stored_once(self):
        self.add("buy milk")
        self.restart()
        self.assertEqual(self.add("buy milk"), 200)
        self.assertEqual(self.note(), "buy milk")
        self.add("buy milk", "f" * 32)                                    # written a second time on purpose
        self.assertEqual(self.note(), "buy milk\nbuy milk")

    def test_a_tick_must_say_which_step_it_is_about(self):
        s, _, raw = self.post(f"/api/tasks/{self.t['id']}/step", {"index": 0, "done": True})
        self.assertEqual(s, 400)
        self.assertIn(b"reload the board", raw)
        self.assertEqual(self.store.get(self.t["id"])["steps_done"], [])

    def test_a_step_keeps_its_mark_when_the_board_restarts(self):
        before = redact.step_rev(self.t["steps"][0])
        self.assertEqual(self.restart(), before)

    def test_another_board_marks_the_same_step_otherwise(self):
        before = redact.step_rev(self.t["steps"][0])
        with mock.patch.object(redact, "_REV_KEY", b"x"):
            server.App(self.tmp / "other.db")
            self.assertNotEqual(redact.step_rev(self.t["steps"][0]), before)

    def test_the_board_starts_while_another_program_writes(self):
        server.App(self.db)
        c = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(c.close)
        c.execute("BEGIN IMMEDIATE")
        with mock.patch.object(st, "_Tx", side_effect=AssertionError("a write at the start")):
            server.App(self.db)

    def test_a_label_nobody_can_see_is_not_kept(self):
        for by in ("\u200b", " \u200b\u2060 ", "\u202e", "\u3164", "\u2800", "\ufe0f"):
            with self.subTest(by=ascii(by)):
                self.assertEqual(st._actor(by), "cli")
                self.assertEqual(self.store.upsert({"project": "P", "title": "t", "created_by": by}, actor=by)["task"]["created_by"], "cli")
        for by in ("lane/x", "\u00e9t\u00e9", "\u5c71", "\U0001f600", "7"):
            self.assertEqual(st._actor(" %s " % by), by)

    def test_an_agents_line_on_a_task_with_a_full_human_note_goes_in_the_thread(self):
        self.store.set_note(self.t["id"], "x" * (st.LIMITS["note"] - 5), actor="founder")
        self.store.add_to_note(self.t["id"], "checked: 3 of 3", actor="lane/x")
        self.assertEqual([m["text"] for m in self.store.get(self.t["id"])["thread"]], ["checked: 3 of 3"])

    def test_a_file_sent_for_a_closed_task_is_said_to_be_left_out(self):
        one, two = self.tmp / "one.txt", self.tmp / "two.txt"
        one.write_text("1")
        two.write_text("2")
        add = lambda p: {"project": "Shop", "title": "Do it", "key": "k", "steps": [{"text": "a"}, {"text": "b", "attach": str(p)}]}
        self.store.upsert(add(one), actor="agent")
        self.store.set_status(self.t["id"], "done", actor="founder")
        self.assertEqual(self.store.upsert(add(one), actor="agent")["left_out"], [])     # it is there: nothing to say
        self.assertEqual(self.store.upsert(add(two), actor="agent")["left_out"], [{"path": str(two), "step": 2}])
        out = self.ftask("add", "--json", "-", input=json.dumps(add(two)))
        self.assertIn(f"attach {self.t['id']} PATH --step 2", out.stderr)
        with mock.patch("builtins.open", side_effect=AssertionError("read although its name does not fit")):
            self.assertFalse(st._has_file(self.store.get(self.t["id"]), 1, str(two)))
        call = mock.Mock(actor="agent")
        self.assertIn(f"{two} (step 2)", mcp.t_add(self.store, add(two), call)["warning"])
        one.write_text("changed")
        self.assertEqual(len(self.store.upsert(add(one), actor="agent")["left_out"]), 1)
        self.assertEqual([f["name"] for f in self.store.get(self.t["id"])["files"]], ["one.txt"])


for name in [n for n in dir(HttpTests) if n.startswith("test_")]:         # only the set-up is shared
    setattr(SameMomentTests, name, None)
del HttpTests
