import json
import unittest

from helpers import TempDbCase
from ftask import store as st
from ftask import waiting


class AnswerTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.t = self.s.upsert({"project": "P", "title": "Pick", "key": "a/q", "steps": [
            {"text": "Night?", "choices": ["Sun", "Sat"]},
            {"text": "Games?", "choices": ["chess", "Other", "None"], "multi": True},
            "plain",
        ]}, actor="agent")["task"]

    def test_steps_validated(self):
        bad = [
            {"text": "q", "choices": ["only"]},
            {"text": "q", "choices": ["a", "a"]},
            {"text": "q", "choices": "a,b"},
            {"text": "q", "multi": True},
            {"text": "q", "choices": ["a", "b"], "multi": "yes"},
            {"text": "q", "choices": [str(i) for i in range(21)]},
        ]
        for step in bad:
            with self.assertRaises(st.ValidationError, msg=step):
                self.s.upsert({"project": "P", "title": "x", "steps": [step]})
        self.assertEqual(self.t["steps"][1], {"text": "Games?", "choices": ["chess", "Other", "None"], "multi": True})

    def test_answer_ticks_and_records_event(self):
        r = self.s.set_answer("a/q", 0, ["Sat"], actor="founder")
        self.assertTrue(r["changed"])
        self.assertEqual(r["task"]["answers"], {0: ["Sat"]})
        self.assertEqual(r["task"]["steps_done"], [0])
        ev = self.s.task_events("a/q")[-1]
        self.assertEqual((ev["kind"], ev["actor"]), ("answer", "founder"))
        self.assertEqual(ev["detail"]["chosen"], ["Sat"])
        self.assertTrue(waiting.matches(ev, "answer") and waiting.matches(ev, "any"))
        self.assertFalse(self.s.set_answer("a/q", 0, "Sat", actor="founder")["changed"])

    def test_multi_keeps_choice_order_and_clear_unticks(self):
        t = self.s.set_answer("a/q", 1, ["None", "chess"], actor="founder")["task"]
        self.assertEqual(t["answers"][1], ["chess", "None"])
        t = self.s.set_answer("a/q", 1, [], actor="founder")["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({}, []))

    def test_own_answer(self):
        t = self.s.set_answer("a/q", 0, [], "  Monday 21:00 ", actor="founder")["task"]
        self.assertEqual((t["answers"][0], t["steps_done"]), (["Monday 21:00"], [0]))
        self.assertEqual(self.s.task_events("a/q")[-1]["detail"]["other"], "Monday 21:00")
        with self.assertRaises(st.ValidationError):  # single: a choice and an own answer together
            self.s.set_answer("a/q", 0, ["Sun"], "Mon")
        t = self.s.set_answer("a/q", 0, [], "Sat")["task"]  # typed a choice: counts as that choice
        self.assertEqual(t["answers"][0], ["Sat"])
        t = self.s.set_answer("a/q", 1, ["Other", "chess"], "Chess")["task"]
        self.assertEqual(t["answers"][1], ["chess", "Other", "Chess"])
        t = self.s.set_answer("a/q", 1, [], "")["task"]
        self.assertNotIn(1, t["answers"])

    def test_answer_errors(self):
        for idx, chosen in ((0, ["Mon"]), (0, ["Sun", "Sat"]), (2, ["x"]), (9, ["Sun"]), (0, [1])):
            with self.assertRaises(st.ValidationError):
                self.s.set_answer("a/q", idx, chosen)

    def test_update_keeps_answer_only_while_question_unchanged(self):
        self.s.set_answer("a/q", 0, ["Sun"], actor="founder")
        self.s.set_answer("a/q", 1, ["Other"], actor="founder")
        steps = [dict(x) for x in self.t["steps"]]
        steps[1]["choices"] = ["chess", "Other", "Chess"]
        t = self.s.upsert({"project": "P", "title": "Pick", "key": "a/q", "steps": steps})["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({0: ["Sun"]}, [0]))
        t = self.s.upsert({"project": "P", "title": "Pick", "key": "a/q", "steps": steps[:2]})["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({}, []))

    def test_notes_lists_answers(self):
        self.s.set_answer("a/q", 0, ["Sun"], actor="founder")
        rows = self.s.notes()
        self.assertEqual(rows[0]["answers"], [{"step": 1, "question": "Night?", "chosen": ["Sun"]}])


if __name__ == "__main__":
    unittest.main()
