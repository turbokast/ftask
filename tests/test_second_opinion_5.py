"""What an approval shows is what is stored, and a tick belongs to the words that were ticked
(a second opinion's findings)."""
import json
import unittest
from datetime import datetime

import test_approve_e2e as ap
from helpers import TempDbCase
from ftask import store as st
from chromecase import CHROME

KEY = "p/mail"


class HiddenCharactersTests(TempDbCase):
    """An agent's text to approve, its recipient and its subject hold nothing that shows something else than what is stored."""
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def put(self, **kw):
        step = {"text": "Approve this email", "approve": True, "value": "Hello Sam", "to": "sam@example.com", "subject": "The pilot", **kw}
        return self.s.upsert({"project": "P", "title": "Mail", "key": KEY, "steps": ["Read it", step]}, actor="p/claude")["task"]

    EVERYWHERE = [*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200B, 0x2060, 0xFEFF]

    def test_they_are_refused_with_the_character_and_the_place(self):
        for field, codes in (("value", self.EVERYWHERE), ("to", self.EVERYWHERE + [0x200E, 0x200F, 0x061C]), ("subject", self.EVERYWHERE + [0x200E, 0x200F, 0x061C])):
            for code in codes:
                with self.subTest(field=field, code=hex(code)):
                    with self.assertRaisesRegex(st.ValidationError, r"^step 2 %s .*U\+%04X.* character 4\b" % (field, code)):
                        self.put(**{field: "abc" + chr(code) + "def"})
        with self.assertRaises(st.NotFound):
            self.s.get(KEY)

    def test_at_the_start_and_the_end_too(self):
        for field in ("value", "to", "subject"):
            for v in ("\ufeffabc", "abc\u200b"):
                with self.subTest(field=field, v=ascii(v)), self.assertRaises(st.ValidationError):
                    self.put(**{field: v})

    def test_joined_emoji_and_other_scripts_stay(self):
        family, persian, mark = "\U0001F468\u200d\U0001F469\u200d\U0001F467", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", "\u05d0\u200f!\u200e"
        for field in ("value", "to", "subject"):
            for v in (family, persian):
                with self.subTest(field=field, v=ascii(v)):
                    self.assertEqual(self.put(**{field: v})["steps"][1][field], v)
        self.assertEqual(self.put(value=mark)["steps"][1]["value"], mark)       # direction marks are ordinary in a Hebrew or Arabic text

    def test_a_value_to_paste_is_kept_as_it_is(self):
        self.s.upsert({"project": "P", "title": "Paste", "key": "p/v", "steps": [{"text": "Paste it", "value": "a\u200bb"}]}, actor="p/claude")
        self.assertEqual(self.s.get("p/v")["steps"][0]["value"], "a\u200bb")

    def test_their_own_words_are_never_refused_for_it(self):
        self.put()
        mine = "Hello\u200b \u202eSam"
        self.s.set_approval(KEY, 1, "changed", mine, actor="founder")
        self.assertEqual(self.s.approvals(KEY)[0]["text"], mine)
        self.s.add_message(KEY, mine)
        self.s.set_note(KEY, mine, actor="founder")
        self.assertIn(mine, self.s.get(KEY)["note"])

    def test_a_task_stored_with_them_still_opens_and_can_be_decided(self):
        self.put()
        steps = self.s.get(KEY)["steps"]
        steps[1].update(to="alice@example.com\u202emoc.live@bob", value="Hello\u200b")
        c = self.s._conn()
        c.execute("UPDATE tasks SET steps=? WHERE key=?", (json.dumps(steps), KEY))
        c.commit()
        c.close()
        self.assertEqual(self.s.get(KEY)["steps"], steps)
        self.s.upsert({"project": "P", "title": "Another title", "key": KEY}, actor="p/claude")
        self.s.set_approval(KEY, 1, "as_written", actor="founder")
        self.assertEqual(self.s.approvals(KEY)[0]["text"], "Hello\u200b")


class TickTests(TempDbCase):
    """A tick is for the words that were ticked."""
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def put(self, *steps):
        return self.s.upsert({"project": "P", "title": "Pay", "key": KEY, "steps": list(steps)}, actor="p/claude")["task"]

    def test_other_words_take_the_tick_away_and_only_there(self):
        self.put("Pay the $50 invoice", "File it")
        self.s.set_step(KEY, 0, True, actor="founder")
        self.s.set_step(KEY, 1, True, actor="founder")
        self.assertEqual(self.put("Pay the $5000 invoice", "File it")["steps_done"], [1])
        self.assertEqual(self.put("Pay the $50 invoice", "File it")["steps_done"], [1])         # it does not come back by itself

    def test_another_link_or_value_keeps_it(self):
        step = {"text": "Pay the invoice", "link": "https://example.com/a", "value": "INV-1"}
        self.put(step)
        self.s.set_step(KEY, 0, True, actor="founder")
        self.assertEqual(self.put({**step, "link": "https://example.com/b"})["steps_done"], [0])
        self.assertEqual(self.put({**step, "value": "INV-2"})["steps_done"], [0])
        self.assertEqual(self.put({"text": "Pay the invoice"})["steps_done"], [0])

    def test_two_steps_that_changed_places_lose_theirs(self):
        self.put("Pay Ann", "Pay Bob")
        self.s.set_step(KEY, 0, True, actor="founder")
        self.assertEqual(self.put("Pay Bob", "Pay Ann")["steps_done"], [])


class UsedApprovalTests(TempDbCase):
    """On purpose: a text that was sent already is not asked about again when a file on the task changes, and is never ready again."""
    def test_another_file_after_it_was_used(self):
        s = st.Store(self.db)
        f = self.tmp / "invoice.txt"
        for used in (False, True):
            with self.subTest(used=used):
                key = f"p/used{used}"
                f.write_text("one")
                s.upsert({"project": "P", "title": "Send", "key": key, "steps": [{"text": "Approve", "approve": True, "value": "Hi"}]}, actor="p/claude")
                s.attach_path(key, str(f), by="p/claude")
                s.set_approval(key, 0, "as_written", actor="founder")
                if used:
                    s.mark_used(key, 0, actor="p/claude")
                f.write_text("two")
                s.attach_path(key, str(f), by="p/claude")
                a = s.approvals(key)[0]
                self.assertEqual((a["decision"], a["ready"]), ("as_written" if used else "stale", False))


@unittest.skipUnless(CHROME, "Chrome is not installed")
class YearTests(ap.ApproveUiCase):
    """Not before: with the year when it is not this one."""
    def lines(self, when):
        self.make(steps=["Read the brief", self.step(not_before=when)])
        self.open_board()
        return self.js("[...document.querySelectorAll('li.approve-step .ap-meta')].map(e => e.textContent).filter(t => t.startsWith('Not before'))")

    def test_the_year_shows_when_it_is_another_one(self):
        year = datetime.now().year
        for y in (year - 1, year, year + 1):
            with self.subTest(year=y):
                line, = self.lines(f"{y}-06-08T09:00:00Z")
                self.assertIn("8", line)
                (self.assertNotIn if y == year else self.assertIn)(str(y), line)


if __name__ == "__main__":
    unittest.main()
