"""A last step that only says "Press Done" is dropped. Only a bare one on a new task: a step that carries anything else, or a task that already has one
(dropping it would change the step count and clear their ticks), is left as it is; the board hides the old ones."""
from helpers import TempDbCase
from ftask import store as st


class PressDoneTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def add(self, steps, key="k"):
        return self.s.upsert({"project": "P", "title": "T", "key": key, "steps": steps}, actor="agent")["task"]

    def test_a_bare_press_done_last_step_is_dropped_on_a_new_task(self):
        for n, last in enumerate(("Press Done", "Then press Done when it is sent.", "Click the Done button", "When finished, press Done")):
            with self.subTest(last=last):
                t = self.add(["Read the brief", last], key=f"k{n}")
                self.assertEqual([s["text"] for s in t["steps"]], ["Read the brief"])

    def test_a_step_that_says_more_or_carries_something_is_kept(self):
        for last in ({"text": "Press Done, then reply with the code"}, {"text": "Press Done", "link": "https://example.com/"},
                     {"text": "Done means approved"}, {"text": "Press Done and I will send it"}):
            with self.subTest(last=last):
                t = self.add(["Read the brief", last], key="m" + str(abs(hash(str(last)))))
                self.assertEqual(len(t["steps"]), 2)

    def test_only_the_last_step_is_looked_at(self):
        t = self.add(["Press Done", "Then upload the file"])
        self.assertEqual(len(t["steps"]), 2)

    def test_a_task_that_already_has_one_keeps_it_so_its_ticks_stay(self):
        # stored before the rule (as it is in the data of older tasks)
        t = self.add(["Read the brief"], key="old")
        c = self.s._conn()
        with c:
            c.execute("UPDATE tasks SET steps=? WHERE id=?", ('[{"text": "Read the brief"}, {"text": "Press Done"}]', t["id"]))
        c.close()
        again = self.add(["Read the brief", "Press Done"], key="old")
        self.assertEqual(len(again["steps"]), 2)

    def test_the_page_hides_the_same_steps(self):
        from ftask import server
        page = server.UI_PATH.read_text(encoding="utf-8")
        self.assertIn("function pressDone(", page)
        self.assertIn("if (i >= stepCount(t)) return;", page)
