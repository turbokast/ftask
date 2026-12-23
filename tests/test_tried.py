"""A do / console / sign-in task for the human must say what the agent tried first."""
from helpers import TempDbCase
from ftask import store as st


class TriedTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def add(self, **kw):
        d = {"project": "Shop", "title": "Click the thing", "key": "k"}
        d.update(kw)
        return self.s.upsert(d, actor="shop/claude")

    def test_try_first_kinds_need_tried(self):
        for kind in st.TRY_FIRST_KINDS:
            with self.subTest(kind=kind), self.assertRaises(st.ValidationError) as e:
                self.add(key="k-" + kind, kind=kind)
            self.assertIn("--tried", str(e.exception))

    def test_with_tried_it_is_kept_and_shown(self):
        t = self.add(kind="console", tried="the password manager has no Stripe login; the API key lacks the Connect scope")["task"]
        self.assertIn("Connect scope", t["tried"])
        self.assertIn("tried:", self.ftask("show", "k", check=0).stdout)

    def test_other_kinds_and_no_kind_are_unaffected(self):
        self.add(key="a", kind="decide")
        self.add(key="b")
        self.add(key="c", kind="pay")

    def test_the_agents_own_tasks_are_exempt(self):
        self.add(key="acme/agents/x", kind="do")
        self.add(key="d", kind="do", title="Agent: tidy the list")
        self.add(key="e", kind="do", project="Agents")
        self.add(key="f", kind="do", waiting_on="date 2026-12-20 (agent does this)")

    def test_existing_task_can_be_updated_without_tried(self):
        c = st.connect(self.db)   # a task made before the rule, straight into the table
        try:
            c.execute("INSERT INTO tasks(id,key,project,title,created_at,updated_at,kind) "
                      "VALUES ('old001','old','Shop','Old','2026-12-01T00:00:00.000Z','2026-12-01T00:00:00.000Z','do')")
            c.commit()
        finally:
            c.close()
        r = self.s.upsert({"project": "Shop", "title": "Old, reworded", "key": "old", "kind": "do"}, actor="shop/claude")
        self.assertEqual(r["action"], "updated")

    def test_changing_kind_to_try_first_needs_tried(self):
        self.add(kind="decide")
        with self.assertRaises(st.ValidationError):
            self.add(kind="do")
        self.add(kind="do", tried="tried the API: 403 without the human's admin role")

    def test_cli_flag(self):
        r = self.ftask("add", "--project", "Shop", "--title", "t", "--key", "z", "--kind", "do", check=None)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--tried", r.stderr)
        self.ftask("add", "--project", "Shop", "--title", "t", "--key", "z", "--kind", "do", "--tried", "no login saved", check=0)
        self.assertEqual(self.s.get("z")["tried"], "no login saved")


class NoticeTests(TempDbCase):
    """Default and proceed: a notice is made already done and never sits in To do."""

    def test_notice_is_made_done_and_needs_no_tried(self):
        s = st.Store(self.db)
        t = s.upsert({"project": "Shop", "title": "Done for you: picked the blue icon", "key": "n", "kind": "notice",
                      "why": "Your rule: reversible, no spend. Blue tested better."}, actor="shop/claude")["task"]
        self.assertEqual(t["status"], "done")
        self.assertEqual([x["id"] for x in s.list(("open",))], [])
        self.assertEqual(s.unhandled(), [])   # an agent's own close is not a human action to confirm

    def test_undo_reaches_the_agent_as_a_founder_message(self):
        s = st.Store(self.db)
        t = s.upsert({"project": "Shop", "title": "Done for you: x", "key": "n2", "kind": "notice"}, actor="shop/claude")["task"]
        s.add_message(t["id"], "Undo this, please.", actor="founder")
        self.assertEqual([u["key"] for u in s.unhandled()], ["n2"])   # chased until the agent confirms it undid it
