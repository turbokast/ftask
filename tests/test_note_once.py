"""A note saved from the board's page carries a mark: sent again it is stored once and never put back over what was written since, and a save
that another one took the place of is not stored when it arrives late. On air an emptied box takes the words back."""
import unittest

import helpers
from ftask import store as st

A, B, C = ("%032x" % i for i in (1, 2, 3))


class NoteOnceTests(helpers.TempDbCase):
    def setUp(self):
        super().setUp()
        self.store = st.Store(self.db)
        self.store.upsert({"project": "P", "title": "T", "key": "t/n"}, actor="agent")

    def theirs(self, note, **kw):
        return self.store.set_note("t/n", note, actor="founder", **kw)

    def note(self):
        return self.store.get("t/n")["note"]

    def test_sent_again_it_does_not_come_back_over_a_later_note(self):
        self.theirs("Ring Sam", base="", once=A)
        self.theirs("", base="Ring Sam")
        r = self.theirs("Ring Sam", base="", once=A)
        self.assertEqual((self.note(), r["changed"], r["task"]["note"]), ("", False, ""))

    def test_an_earlier_save_that_arrives_late_is_not_stored(self):
        self.theirs("Ring Ann", base="", sent=["Ring Sam"], once=B, over=[A])
        self.theirs("Ring Sam", base="", once=A)
        self.assertEqual(self.note(), "Ring Ann")
        self.theirs("Ring Bob", base="Ring Ann", once=C)
        self.assertEqual(self.note(), "Ring Bob")

    def test_words_they_took_back_do_not_return_with_a_save_that_arrives_late(self):
        for old in ("", "Old"):
            with self.subTest(old=old):
                self.theirs(old)
                a, b = ("%032x" % (i + len(old) * 10) for i in (7, 8))
                self.theirs(old, base=old, sent=["Ring Sam"], once=b, over=[a])
                self.theirs("Ring Sam", base=old, once=a)
                self.assertEqual(self.note(), old)

    def test_words_taken_back_leave_an_agents_note_the_agents(self):
        self.store.set_note("t/n", "Checked", actor="agent")
        self.theirs("Checked", base="Checked", sent=["Checked\nRing Sam"], once=B, over=[A])
        self.assertNotIn("founder", [e["actor"] for e in self.store.task_events(self.store.get("t/n")["id"]) if e["kind"] == "note"])
        self.store.set_note("t/n", "Checked twice", actor="agent")      # not refused as the human's own words
        self.assertEqual(self.note(), "Checked twice")

    def test_an_agents_note_put_back_as_it_was_is_the_agents_again(self):
        for air in (False, True):
            with self.subTest(air=air):
                self.store.set_note("t/n", "Checked %s" % air, actor="agent")
                base = self.note()
                if air:
                    self.theirs("Ring Sam", append=True)
                    self.theirs("", append=True, instead="Ring Sam")
                else:
                    self.theirs(base + "\nRing Sam", base=base)
                    with self.assertRaises(st.HumansNote):
                        self.store.set_note("t/n", "Other", actor="agent")
                    self.theirs(base, base=base + "\nRing Sam")
                self.store.set_note("t/n", "Checked twice", actor="agent")
                self.assertEqual(self.note(), "Checked twice")

    def test_a_save_that_changed_nothing_is_known_when_it_is_sent_again(self):
        self.theirs("Ring Sam")
        self.theirs("Ring Sam", base="", once=A)
        self.theirs("")
        self.theirs("Ring Sam", base="", once=A)
        self.assertEqual(self.note(), "")

    def test_the_same_words_as_an_agents_note_are_theirs_once_they_had_emptied_it(self):
        self.store.set_note("t/n", "Wait", actor="agent")
        self.theirs("Wait for Ben", base="Wait")
        self.theirs("", base="Wait for Ben")
        self.theirs("Wait", base="")
        with self.assertRaises(st.HumansNote):
            self.store.set_note("t/n", "Other", actor="agent")
        self.assertEqual(self.note(), "Wait")

    def test_words_that_never_came_take_nothing_of_the_same_words_there(self):
        self.theirs("Ring Sam")                                             # somebody else, or they on their phone
        self.theirs("", base="", sent=["Ring Sam"], once=B, over=[A])
        self.assertEqual(self.note(), "Ring Sam")
        self.theirs("", base="", sent=["Ring Sam"], once=C, over=[None])    # not known (a page from before): as it was
        self.assertEqual(self.note(), "")

    def test_a_wording_whose_text_did_not_fit_counts_when_it_came(self):
        """The marks of all of them go along, the texts only of the last ones."""
        self.theirs("Ring Sam\nLong")
        self.theirs("Long", base="Ring Sam\nLong", once=A)
        self.theirs("Ring Sam\nLong", base="Ring Sam\nLong", sent=["Long two"], once=B, over=[A, C])
        self.assertEqual(self.note(), "Ring Sam\nLong")
        d, e, f = ("%032x" % i for i in (11, 12, 13))
        self.theirs("Ring Sam\nLong\nA line", base="Ring Sam\nLong", once=d)
        self.theirs("Long", base="Ring Sam\nLong", sent=["Long three"], once=f, over=[d, e])
        self.assertEqual(self.note(), "Long")

    def test_a_note_of_spaces_is_emptied_too(self):
        self.store.set_note("t/n", "Wait", actor="agent")
        for x in ("Wait x", " ", "Wait"):
            self.theirs(x)
            if x == " ":
                self.assertEqual(self.store.human_note(self.store._conn(), self.store.get("t/n")["id"]), "")
        with self.assertRaises(st.HumansNote):
            self.store.set_note("t/n", "Other", actor="agent")

    def test_a_line_they_took_out_and_put_back_is_there_when_no_answer_came(self):
        for n, texts in enumerate((("P\nQ\nx", "P\nx", "P\nQ\nx"), ("P\nQ\nx", "", "P\nQ"), ("P\nQ\nx", "P", "P\nQ", "Q", "P\nQ"))):
            with self.subTest(texts=texts):
                self.theirs("P\nQ")
                marks = ["%032x" % (100 * n + i + 1000) for i in range(len(texts))]
                for i, x in enumerate(texts):
                    self.theirs(x, base="P\nQ", sent=list(texts[:i]), once=marks[i], over=marks[:i])
                    self.assertEqual(self.note(), x)

    def test_a_line_another_device_took_out_last_stays_out(self):
        self.theirs("P\nQ")
        self.theirs("P", base="P\nQ", once=A)
        self.theirs("P\nQ\nx", base="P\nQ", sent=["P"], once=B, over=[A])
        self.theirs("P\nx")                                                 # on their phone
        self.theirs("P\nQ\nx2", base="P\nQ", sent=["P", "P\nQ\nx"], once=C, over=[A, B])
        self.assertEqual(self.note(), "P\nx2")

    def test_a_line_put_back_and_taken_out_again_on_another_device_stays_out(self):
        """Whoever took it out last decides."""
        for n, (saves, want) in enumerate(((("page P", "phone P Q", "phone P", "page P Q x"), "P x"),
                                           (("page P", "phone P Q", "page P Q", "phone P", "page P Q x"), "P x"),
                                           (("page P Q x", "page P x", "phone P Q x", "phone P x", "page P Q x y"), "P x y"),
                                           (("phone P Q R", "page P", "page P Q x"), "P Q x R"))):      # the page took Q out itself: it comes back
            with self.subTest(saves=saves):
                self.theirs("P\nQ")
                sent, marks = [], []
                for i, save in enumerate(saves):
                    who, *text = save.split()
                    text = "\n".join(text)
                    if who == "phone":
                        self.theirs(text)
                        continue
                    m = "%032x" % (100 * n + i + 5000)
                    self.theirs(text, base="P\nQ", sent=list(sent), once=m, over=list(marks))
                    sent.append(text)
                    marks.append(m)
                self.assertEqual(self.note().split(), want.split())

    def test_a_line_that_went_from_the_box_too_comes_back_when_it_is_typed_again(self):
        """Somebody else had taken it out of the note before: the box was still the last to take it out."""
        for n, (who, first, texts, want) in enumerate((("founder", "P", ("P\nx", "P\nx\nQ"), "P x Q"), ("founder", "P", ("P", "P\nQ"), "P Q"),
                                                       ("agent", "P", ("P\nx", "P\nx\nQ"), "P x Q"), ("founder", "P\nQ2", ("P\nQ1", "P\nQ"), "P Q Q2"))):
            with self.subTest(n=n):
                key = "t/box%d" % n
                self.store.upsert({"project": "P", "title": "T", "key": key}, actor="agent")
                self.store.set_note(key, "P\nQ", actor=who)
                self.store.set_note(key, first, actor=who)
                a, b = ("%032x" % (100 * n + i + 7000) for i in (1, 2))
                self.store.set_note(key, texts[0], actor="founder", base="P\nQ", once=a)
                self.store.set_note(key, texts[1], actor="founder", base="P\nQ", sent=[texts[0]], once=b, over=[a])
                self.assertEqual(self.store.get(key)["note"].split(), want.split())

    def test_an_agents_note_that_ends_in_a_space_is_the_agents_again_too(self):
        self.store.set_note("t/n", "Checked ", actor="agent")
        self.theirs("Ring Sam", append=True)
        self.theirs("", append=True, instead="Ring Sam")
        self.store.set_note("t/n", "Checked twice", actor="agent")
        self.assertEqual(self.note(), "Checked twice")

    def test_words_on_air_that_never_came_take_nothing_and_blank_lines_stay(self):
        self.theirs("Ring Sam")
        self.theirs("", append=True, instead="Ring Sam", once=B, over=[A])
        self.assertEqual(self.note(), "Ring Sam")
        self.theirs("Old")
        self.theirs("Ring Sam", append=True, once=C)
        self.theirs("Old\n\nRing Sam\n\nLater")
        self.theirs("Ring Ann", append=True, instead="Ring Sam", once="%032x" % 9, over=[C])
        self.assertEqual(self.note(), "Old\n\nRing Ann\n\nLater")

    def test_words_on_air_that_came_are_taken_back_from_where_they_stand(self):
        for words, want in (("", "Old\nLater"), ("Ring Ann", "Old\nRing Ann\nLater")):
            with self.subTest(words=words):
                a, b = ("%032x" % (i + len(words) * 10) for i in (4, 5))
                self.theirs("Old")
                self.theirs("Ring Sam", append=True, once=a)
                self.theirs("Later", append=True)
                self.theirs(words, append=True, instead="Ring Sam", once=b, over=[a])
                self.assertEqual(self.note(), want)
        self.theirs("")
        self.theirs("  Ring Sam", append=True, once="%032x" % 91)
        self.theirs("Later", append=True)
        self.theirs("", append=True, instead="  Ring Sam", once="%032x" % 92, over=["%032x" % 91])
        self.assertEqual(self.note(), "Later")

    def test_a_save_that_changed_nothing_is_no_time_of_theirs(self):
        """The page tries again by itself, perhaps with nobody there."""
        t = self.store.get("t/n")
        self.theirs("", base="", sent=["Ring Sam"], once=B, over=[A])
        self.assertIn("note-same", [e["kind"] for e in self.store.task_events(t["id"])])
        c = self.store._conn()
        try:
            self.assertEqual([st._founder_timeline(c), st._founder_events(c, [t["id"]]), st._founder_events(c, [t["id"], "x"])], [[], {}, {}])
        finally:
            c.close()

    def test_words_on_air_are_taken_back_from_the_end_only(self):
        for old, words, want in (("Ring Sam", "Ring Sam", ""), ("Old\nRing Sam", "Ring Sam", "Old"), ("In a box", "x", "In a box"),
                                 ("Ring Sam\nLater", "Ring Sam", "Ring Sam\nLater"), ("Old", "", "Old")):
            with self.subTest(old=old):
                self.theirs(old)
                self.theirs("", append=True, instead=words)
                self.assertEqual(self.note(), want)


if __name__ == "__main__":
    unittest.main()
