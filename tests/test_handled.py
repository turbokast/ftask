"""Confirming human actions: every human close or message needs an agent `ftask handled`;
`ftask unhandled` lists the ones nobody confirmed, so a follow-up loop can chase them."""
from helpers import TempDbCase
from ftask import store as st

KEY = "acme/followup/demo"


class HandledTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "F", "title": "Agent: scope it", "key": KEY, "steps": ["one"]}, actor="f/claude")

    def ids(self):
        return [r["id"] for r in self.s.unhandled()]

    def test_agent_close_needs_nothing(self):
        self.s.set_status(KEY, "done", actor="f/claude")
        self.assertEqual(self.ids(), [])

    def test_founder_close_is_unhandled_until_confirmed(self):
        self.s.set_status(KEY, "done", actor="founder")
        rows = self.s.unhandled()
        self.assertEqual([r["key"] for r in rows], [KEY])
        self.assertEqual(rows[0]["founder_kind"], "done")
        self.s.add_reply(KEY, "on it", actor="f/claude")     # a reply does not confirm a close
        self.assertEqual(len(self.ids()), 1)
        r = self.s.add_handled(KEY, "Scoped; plan in docs/x.md", actor="f/claude")
        self.assertEqual(r["task"]["status"], "done")
        self.assertEqual(self.ids(), [])

    def test_founder_refused(self):
        self.s.set_status(KEY, "done", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.s.add_handled(KEY, "x", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.s.add_handled(KEY, "  ", actor="f/claude")

    def test_reopened_is_not_listed_and_a_new_close_needs_a_new_confirmation(self):
        self.s.set_status(KEY, "done", actor="founder")
        self.s.add_handled(KEY, "done", actor="f/claude")
        self.s.set_status(KEY, "open", actor="founder")
        self.assertEqual(self.ids(), [])
        self.s.set_status(KEY, "cancelled", actor="founder")
        self.assertEqual(len(self.ids()), 1)

    def test_message_confirmed_by_reply(self):
        self.s.add_message(KEY, "also do Y", actor="founder")
        self.assertEqual(len(self.ids()), 1)
        self.s.add_reply(KEY, "will do", actor="f/claude")
        self.assertEqual(self.ids(), [])

    def test_older_than_and_since(self):
        self.s.set_status(KEY, "done", actor="founder")
        self.assertEqual(self.s.unhandled(older_than_s=3600), [])
        self.assertEqual(self.s.unhandled(since="2999-01-01T00:00:00.000Z"), [])
        self.assertEqual(len(self.s.unhandled(since="2000-01-01T00:00:00.000Z")), 1)


class UnhandledCostTests(TempDbCase):
    def _board(self, n):
        import os
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = st.Store(os.path.join(tmp.name, "tasks.db"))
        for i in range(n):
            key = "cost/%04d/t" % i
            s.upsert({"project": "P", "title": "T %d" % i, "key": key}, actor="f/claude")
            s.set_status(key, "done", actor="founder")
            s.add_handled(key, "did it", actor="f/claude")
        return s

    def _selects(self, s):
        n = [0]

        def count(sql):
            if sql.lstrip().upper().startswith("SELECT"):
                n[0] += 1
        orig = s._conn

        def patched():
            c = orig()
            c.set_trace_callback(count)
            return c
        s._conn = patched
        try:
            self.assertEqual(s.unhandled(), [])
        finally:
            s._conn = orig
        return n[0]

    def test_confirmed_closes_cost_the_same_selects(self):
        self.assertEqual(self._selects(self._board(5)), self._selects(self._board(40)))


class UnhandledCasesTests(TempDbCase):
    def test_result_cases(self):
        import sqlite3
        from datetime import datetime, timedelta, timezone
        s = st.Store(self.db)

        def mk(key):
            s.upsert({"project": "P", "title": "T " + key, "key": key}, actor="f/claude")
        mk("c/open-close")
        s.set_status("c/open-close", "done", actor="founder")
        mk("c/handles")
        s.set_status("c/handles", "done", actor="founder")
        s.add_handled("c/handles", "did it", actor="f/claude")
        mk("c/reply-only")
        s.set_status("c/reply-only", "done", actor="founder")
        s.add_reply("c/reply-only", "on it", actor="f/claude")
        mk("m/replied")
        s.add_message("m/replied", "also do Y")
        s.add_reply("m/replied", "will do", actor="f/claude")
        mk("c/reopened")
        s.set_status("c/reopened", "done", actor="founder")
        s.set_status("c/reopened", "open", actor="founder")
        mk("ask/quiet-one")
        s.add_message("ask/quiet-one", "has the hotel replied?")
        s.add_reply("ask/quiet-one", "on it", actor="f/claude")
        old = (datetime.now(timezone.utc) - timedelta(minutes=100)).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        c = sqlite3.connect(self.db)
        tid = c.execute("SELECT id FROM tasks WHERE key=?", ("ask/quiet-one",)).fetchone()[0]
        c.execute("UPDATE events SET at=? WHERE task_id=? AND kind IN ('message','reply')", (old, tid))
        c.commit()
        c.close()

        keys = [r["key"] for r in s.unhandled()]
        self.assertEqual(keys, ["c/open-close", "c/reply-only", "ask/quiet-one"])
        row = [r for r in s.unhandled() if r["key"] == "c/open-close"][0]
        self.assertEqual(row["founder_kind"], "done")
        self.assertEqual(set(row), {"wanted", "taken", "id", "key", "project", "title", "status", "created_by",
                                    "founder_seq", "founder_kind", "founder_at", "owner"})
        self.assertEqual(s.unhandled(since="2999-01-01T00:00:00.000Z"), [])
        self.assertEqual(s.unhandled(older_than_s=3600), [r for r in s.unhandled() if r["key"] == "ask/quiet-one"])
        self.assertEqual(len(s.unhandled(since="2000-01-01T00:00:00.000Z")), 3)
