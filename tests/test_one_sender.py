"""One agent sends an approved text: `ftask sending`, the tool ftask_sending, and what a second agent hears."""
import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from helpers import FTASK, TempDbCase
from ftask import mcp
from ftask import store as st

NAME = "shop/claude"


class Case(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "Mail", "key": "a/mail", "steps": [
            {"text": "Look"}, {"text": "Approve", "approve": True, "value": "Hello Sam", "to": "sam@example.com"}]}, actor=NAME)
        self.s.set_approval("a/mail", 1, "as_written")

    def take(self, claim="", **kw):
        return self.s.take_send("a/mail", 1, claim, actor=kw.pop("actor", NAME), **kw)

    def info(self):
        return self.s.approvals("a/mail", 1)[0]

    def lapse(self):
        """The claims now open ran out a minute ago."""
        c = st.connect(self.db)
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        for seq, d in c.execute("SELECT seq, detail FROM events WHERE kind='sending'").fetchall():
            d = json.loads(d)
            if d.get("until"):
                c.execute("UPDATE events SET detail=? WHERE seq=?", (json.dumps(dict(d, until=past)), seq))
        c.commit()
        c.close()


class StoreTests(Case):
    def test_the_first_gets_it_and_the_second_is_told_who_has_it(self):
        a = self.take()
        self.assertTrue(a["ok"] and a["claim"] and a["until"])
        for actor in (NAME, "other/codex"):                 # a name is no proof: two agents can share one
            b = self.take(actor=actor)
            self.assertEqual((b["ok"], b["claim"]), (False, ""))
            self.assertIn(NAME, b["why"])
            self.assertNotIn(a["claim"], json.dumps(b))
        self.assertFalse(self.info()["ready"])
        self.assertEqual(self.info()["sending"]["by"], NAME)

    def test_the_code_is_never_given_to_a_reader(self):
        a = self.take()
        self.assertNotIn(a["claim"], json.dumps([self.info(), self.s.task_events("a/mail"), self.s.get("a/mail")]))

    def test_with_the_code_it_stays_theirs(self):
        a = self.take(minutes=1)
        b = self.take(a["claim"], minutes=30)
        self.assertTrue(b["ok"])
        self.assertGreater(b["until"], a["until"])
        self.assertFalse(self.take()["ok"])
        self.assertFalse(self.take("something else")["ok"])

    def test_released_it_is_free_and_nobody_is_warned(self):
        a = self.take()
        self.assertFalse(self.take("wrong", release=True)["ok"])
        self.assertTrue(self.take(a["claim"], release=True)["ok"])
        self.assertTrue(self.info()["ready"])
        b = self.take()
        self.assertEqual((b["ok"], b["approval"]["unfinished"]), (True, []))
        self.assertFalse(self.take(a["claim"])["ok"])          # the old code opens nothing
        with self.assertRaises(st.ValidationError):
            self.take(release=True)

    def test_a_claim_that_lapsed_is_free_and_the_next_one_is_warned_until_it_is_known(self):
        a = self.take(actor="gone/claude")
        self.lapse()
        self.assertTrue(self.info()["ready"])
        b = self.take()
        self.assertEqual([x["by"] for x in b["approval"]["unfinished"]], ["gone/claude"])
        self.assertFalse(self.take(a["claim"])["ok"])          # it came back too late: somebody else has it now
        self.take(b["claim"], release=True)
        self.assertEqual([x["by"] for x in self.take()["approval"]["unfinished"]], ["gone/claude"])     # another try does not wipe it out

    def test_the_one_that_was_away_can_go_on_when_nobody_took_it(self):
        a = self.take()
        self.lapse()
        b = self.take(a["claim"])
        self.assertEqual((b["ok"], b["approval"]["unfinished"]), (True, []))

    def test_used_ends_it_for_everybody(self):
        a = self.take()
        self.s.mark_used("a/mail", 1, actor=NAME)
        for claim in ("", a["claim"]):
            r = self.take(claim)
            self.assertFalse(r["ok"])
            self.assertIn("already used", r["why"])

    def test_used_without_a_claim_still_works(self):
        self.assertTrue(self.s.mark_used("a/mail", 1, actor=NAME)["changed"])

    def test_a_claim_holds_when_the_human_decides_again_meanwhile(self):
        for again in (dict(decision="as_written"), dict(decision="changed", text="Hello Samuel")):
            a = self.take(actor="gone/claude")
            self.s.set_approval("a/mail", 1, "clear")
            self.assertIn("not decided", self.take()["why"])
            self.s.set_approval("a/mail", 1, **again)
            self.assertIn("gone/claude", self.take()["why"])
            self.assertFalse(self.info()["ready"])
            self.lapse()
            b = self.take()
            self.assertEqual([x["same_text"] for x in b["approval"]["unfinished"]], ["text" not in again])
            self.assertIn("an earlier version" if "text" in again else "this text", st.look_first(b["approval"]))
            self.take(b["claim"], release=True)
            self.take_back(a["claim"])

    def take_back(self, code):
        self.assertTrue(self.take(code, release=True)["ok"])

    def test_the_holder_gets_the_new_words_and_the_old_ones_do_not_count_as_them(self):
        a = self.take()
        self.s.set_approval("a/mail", 1, "changed", text="Hello Samuel")
        with self.assertRaisesRegex(st.ValidationError, "something else"):
            self.s.mark_used("a/mail", 1, actor=NAME)
        self.assertFalse(self.info()["used"])
        b = self.take(a["claim"])
        self.assertEqual((b["ok"], b["changed"], b["approval"]["text"]), (True, True, "Hello Samuel"))
        self.assertFalse(self.take(a["claim"])["changed"])
        self.assertTrue(self.s.mark_used("a/mail", 1, actor=NAME)["changed"])
        self.s.set_approval("a/mail", 1, "changed", text="And another")      # what was used is over
        self.assertEqual((self.take()["ok"], self.info()["unfinished"]), (True, []))

    def test_after_a_lapse_the_old_way_works_and_the_code_tells_the_words_apart(self):
        a = self.take()
        self.lapse()
        self.s.set_approval("a/mail", 1, "changed", text="Hello Samuel")
        with self.assertRaisesRegex(st.ValidationError, "something else"):
            self.s.mark_used("a/mail", 1, actor=NAME, claim=a["claim"])
        with self.assertRaises(st.ValidationError):
            self.s.mark_used("a/mail", 1, actor=NAME, claim="nonsense")
        b = self.take()                                          # another agent under the same name
        with self.assertRaisesRegex(st.ValidationError, "something else"):
            self.s.mark_used("a/mail", 1, actor=NAME, claim=a["claim"])
        self.assertTrue(self.s.mark_used("a/mail", 1, actor=NAME, claim=b["claim"])["changed"])
        self.s.set_approval("a/mail", 1, "changed", text="A third")
        self.take()
        self.lapse()
        self.s.set_approval("a/mail", 1, "changed", text="A fourth")
        self.assertTrue(self.s.mark_used("a/mail", 1, actor=NAME)["changed"])          # it knows no claims

    def test_the_warning_names_the_one_that_took_these_very_words(self):
        self.take(actor="first/claude")
        self.lapse()
        self.s.set_approval("a/mail", 1, "changed", text="Hello Samuel")
        self.take(actor="second/claude")
        self.lapse()
        said = st.look_first(self.take(actor="third/claude")["approval"])
        self.assertRegex(said, "^second/claude took the send of this text .*1 more before")

    def steps(self, *steps):
        self.s.upsert({"project": "P", "title": "Mail", "key": "a/mail", "steps": [*steps]}, actor=NAME)
        for i, x in enumerate(steps):
            if x.get("approve"):
                self.s.set_approval("a/mail", i, "as_written")

    def test_a_claim_goes_with_its_words_to_another_step(self):
        sam, ann = ({"text": f"Approve {n}", "approve": True, "value": "Hello", "to": f"{n}@example.com"} for n in ("sam", "ann"))
        self.steps(sam, ann)
        a = self.s.take_send("a/mail", 0, actor=NAME)
        self.steps(ann, {"text": "Look"}, sam)
        self.assertFalse(self.s.take_send("a/mail", 2, actor=NAME)["ok"])
        self.assertTrue(self.s.take_send("a/mail", 0, actor=NAME)["ok"])            # Ann's is another mail
        self.assertTrue(self.s.mark_used("a/mail", 2, actor=NAME, claim=a["claim"])["changed"])
        self.steps({"text": "Look"}, sam)                                           # used is used: nobody is warned of it
        self.assertEqual(self.s.take_send("a/mail", 1, actor=NAME)["approval"]["unfinished"], [])

    def mails(self, *names):
        return [{"text": f"Approve {n}", "approve": True, "value": f"Hello {n}", "to": f"{n}@example.com"} for n in names]

    def test_used_at_the_old_number_does_not_end_the_claim_that_moved_away(self):
        sam, ann = self.mails("sam", "ann")
        self.steps(sam, ann)
        a = self.s.take_send("a/mail", 0, actor=NAME)
        self.steps(ann, sam)
        self.s.mark_used("a/mail", 0, actor="other/codex")
        self.assertFalse(self.s.approvals("a/mail", 1)[0]["ready"])
        self.assertFalse(self.s.take_send("a/mail", 1, actor="other/codex")["ok"])
        self.assertTrue(self.s.mark_used("a/mail", 1, actor=NAME, claim=a["claim"])["changed"])
        self.assertEqual(self.s.approvals("a/mail", 1)[0]["unfinished"], [])

    def test_a_claim_follows_its_step_when_the_words_change_after_the_move(self):
        sam, ann = self.mails("sam", "ann")
        for how in ("the human", "the agent, later", "the agent, in one go", "another heading"):
            with self.subTest(how):
                self.steps(sam, ann)
                a = self.s.take_send("a/mail", 0, actor=NAME)
                now = dict(sam, value="Hi Sam") if how.startswith("the agent") else dict(sam, text="Say yes to Sam") if how == "another heading" else sam
                self.steps(ann, now if how != "the agent, later" else sam)
                if how == "the agent, later":
                    self.steps(ann, now)
                if how == "the human":
                    self.s.set_approval("a/mail", 1, "changed", "Dear Sam")
                self.assertFalse(self.s.take_send("a/mail", 1, actor="other/codex")["ok"])
                self.assertTrue(self.s.approvals("a/mail", 0)[0]["ready"])                  # Ann's was never taken
                b = self.s.take_send("a/mail", 1, a["claim"], actor=NAME)
                self.assertEqual((b["ok"], b["changed"]), (True, how != "another heading"))
                self.lapse()
                said = self.s.take_send("a/mail", 1, actor="other/codex")["approval"]["unfinished"]
                self.assertEqual([x["by"] for x in said], [NAME])
                self.s.mark_used("a/mail", 1, actor="other/codex")                           # ends them all, for the next round

    def test_a_step_that_went_and_came_back_has_its_claim_again(self):
        sam, ann = self.mails("sam", "ann")
        self.steps(sam, ann)
        self.s.set_approval("a/mail", 0, "changed", "Dear Sam")
        self.s.take_send("a/mail", 0, actor=NAME)
        self.steps(ann)
        self.assertTrue(self.s.approvals("a/mail", 0)[0]["ready"])
        self.steps(ann, {"text": "Look"}, sam)
        self.assertFalse(self.s.take_send("a/mail", 2, actor="other/codex")["ok"])
        self.assertTrue(self.s.take_send("a/mail", 0, actor="other/codex")["ok"])

    def test_the_recipient_says_which_mail_it_is_when_heading_and_words_change(self):
        sam, ann = self.mails("sam", "ann")
        for steps in (([sam], [ann, dict(sam, text="Say yes to Sam", value="Hi")]),
                      ([dict(sam, text="Approve")], [dict(ann, text="Approve"), dict(sam, text="Approve", value="Hi", subject="News")]),
                      ([dict(sam, text="Mail 1"), dict(ann, text="Mail 2")], [dict(ann, text="Mail 1"), dict(sam, text="Mail 2", value="Hi")]),
                      ([sam], [{"text": "Look"}], [{"text": "Look"}, dict(sam, value="Hi")]),                      # gone for a while
                      ([sam, ann], [ann], [ann, dict(sam, text="Say yes to Sam", value="Hi")])):
            with self.subTest(steps[-1]):
                self.steps(*steps[0])
                a = self.s.take_send("a/mail", 0, actor=NAME)
                for x in steps[1:]:
                    self.steps(*x)
                self.assertFalse(self.s.take_send("a/mail", 1, actor="other/codex")["ok"])
                if steps[-1][0].get("approve"):
                    self.assertTrue(self.s.approvals("a/mail", 0)[0]["ready"])
                self.assertTrue(self.s.take_send("a/mail", 1, a["claim"], release=True, actor=NAME)["ok"])

    def free(self, index):
        return self.s.approvals("a/mail", index)[0]["ready"]

    def test_a_claim_does_not_stay_with_the_mail_that_took_its_place(self):
        sam, ann, bob = self.mails("sam", "ann", "bob")
        new = dict(sam, value="Hi")
        plain = [{"text": f"Post {n}", "approve": True, "value": n} for n in ("one", "two")]
        for name, *rounds, mine in (("another one", [sam], [ann], [ann, sam], 1), ("with other words", [sam], [ann], [ann, new], 1),
                                    ("two others", [sam, ann], [ann, bob], [ann, bob, new], 2),
                                    ("no approval for a while", [sam], [{"text": "Look"}, ann], [new, ann], 0),
                                    ("nobody named: a guess, until it is back", plain[:1], plain[1:], plain[::-1], 1)):
            with self.subTest(name):
                self.steps(*rounds[0])
                a = self.s.take_send("a/mail", 0, actor=NAME)
                for x in rounds[1:]:
                    self.steps(*x)
                others = [i for i, x in enumerate(rounds[-1]) if i != mine]
                self.assertEqual([self.free(i) for i in others], [True] * len(others))
                for i in others:
                    self.s.mark_used("a/mail", i, actor="other/codex")
                self.assertFalse(self.free(mine))
                self.assertTrue(self.s.take_send("a/mail", mine, a["claim"], release=True, actor=NAME)["ok"])

    def test_new_subjects_and_another_order_in_one_go(self):
        sam, ann = self.mails("sam", "ann")
        for to in (None, "both@example.com"):
            with self.subTest(to):
                one, two = ({k: v for k, v in dict(x, to=to).items() if v} for x in (sam, ann))
                self.steps(one, two)
                a = self.s.take_send("a/mail", 0, actor=NAME)
                self.steps(dict(two, subject="A"), dict(one, subject="S"))
                self.assertEqual((self.free(0), self.free(1)), (True, False))
                self.assertTrue(self.s.take_send("a/mail", 1, a["claim"], release=True, actor=NAME)["ok"])

    def test_one_of_two_alike_used_leaves_the_claim_on_the_other(self):
        one = {"text": "Approve", "approve": True, "value": "Hello"}
        two = dict(one, text="Approve this too")
        for how in ("same name", "other words by the human", "gone for a while"):
            with self.subTest(how):
                self.steps(one, two)
                a = self.s.take_send("a/mail", 0, actor=NAME)
                if how == "other words by the human":
                    self.s.set_approval("a/mail", 0, "changed", "Hi")
                if how == "gone for a while":
                    self.steps(two)
                    self.s.mark_used("a/mail", 0, actor=NAME)
                    self.steps(one, two)
                else:
                    self.s.mark_used("a/mail", 1, actor=NAME if how == "same name" else "other/codex")
                self.assertFalse(self.free(0))
                self.assertTrue(self.s.take_send("a/mail", 0, a["claim"], release=True, actor=NAME)["ok"])

    def test_two_alike_that_went_come_back_with_their_own_claims(self):
        one = {"text": "Approve", "approve": True, "value": "Hello"}
        self.steps(one, one)
        for i, words in enumerate(("Hi one", "Hi two")):
            self.s.set_approval("a/mail", i, "changed", words)
            self.s.take_send("a/mail", i, actor=NAME)
        self.steps({"text": "Look"})
        self.steps(one, one)
        self.assertEqual((self.free(0), self.free(1)), (False, False))

    def test_a_new_subject_and_a_look_alike_in_one_go(self):
        mail = {"text": "Mail 1", "approve": True, "value": "Hello", "to": "sam@example.com"}
        self.steps(mail)
        a = self.s.take_send("a/mail", 0, actor=NAME)
        self.steps(dict(mail, subject="News"), dict(mail, text="Mail 2"))
        for i in (0, 1):                                    # the second has the very words that may be on their way
            self.assertFalse(self.free(i))
            self.assertIn(NAME, self.s.take_send("a/mail", i, actor="other/codex")["why"])
        self.assertTrue(self.s.take_send("a/mail", 0, a["claim"], actor=NAME)["changed"])

    def test_two_subjects_that_change_places_under_numbered_headings(self):
        a_, b_ = ({"text": f"Mail {n}", "approve": True, "value": "Hello", "to": "sam@example.com", "subject": x} for n, x in ((1, "A"), (2, "B")))
        for one, two in ((a_, b_), (a_, {k: v for k, v in b_.items() if k != "subject"}), ({k: v for k, v in a_.items() if k != "subject"}, b_)):
            with self.subTest([one.get("subject"), two.get("subject")]):
                self.steps(one, two)
                self.s.set_approval("a/mail", 0, "changed", "Dear Sam")
                a = self.s.take_send("a/mail", 0, actor=NAME)
                self.steps(dict(two, text="Mail 1"), dict(one, text="Mail 2"))
                self.assertEqual((self.free(0), self.free(1)), (True, False))
                self.assertTrue(self.s.take_send("a/mail", 1, a["claim"], release=True, actor=NAME)["ok"])

    def two_senders(self):
        """One agent took Hello at step 1, another took Hi at step 2, then the human made it Hello there too."""
        one = {"text": "Approve", "approve": True, "value": "Hello"}
        self.steps(one, dict(one, text="Approve this too", value="Hi"))
        x, y = (self.s.take_send("a/mail", i, actor=who)["claim"] for i, who in enumerate(("first/claude", "second/codex")))
        self.s.set_approval("a/mail", 1, "changed", "Hello")
        return x, y

    def test_your_own_code_does_not_give_the_words_another_agent_holds(self):
        x, y = self.two_senders()
        no = self.s.take_send("a/mail", 1, y, actor="second/codex")
        self.assertEqual((no["ok"], no["claim"]), (False, ""))
        self.assertIn("first/claude", no["why"])
        self.assertEqual(self.s.approvals("a/mail", 1)[0]["sending"]["by"], "first/claude")
        self.assertTrue(self.s.take_send("a/mail", 0, x, actor="first/claude")["ok"])
        self.s.mark_used("a/mail", 0, actor="first/claude", claim=x)
        b = self.s.take_send("a/mail", 1, y, actor="second/codex")       # now it is its turn
        self.assertEqual((b["ok"], b["changed"]), (True, True))
        self.assertTrue(self.s.mark_used("a/mail", 1, actor="second/codex", claim=y)["changed"])

    def test_the_one_that_is_refused_can_still_let_go(self):
        x, y = self.two_senders()
        self.assertTrue(self.s.take_send("a/mail", 1, y, release=True, actor="second/codex")["ok"])
        self.assertTrue(self.s.take_send("a/mail", 0, x, release=True, actor="first/claude")["ok"])
        self.assertEqual((self.free(0), self.free(1)), (True, True))

    def test_two_claims_on_one_step_the_first_one_has_it(self):
        x, y = self.two_senders()
        b = self.s.take_send("a/mail", 1, x, actor="first/claude")       # the older code opens the step with its own words
        self.assertTrue(b["ok"])
        self.assertEqual([(r["by"], r["same_text"]) for r in b["approval"]["unfinished"]], [("second/codex", False)])
        self.s.set_approval("a/mail", 1, "changed", "A third")             # neither took these words
        self.assertIn("first/claude", self.s.take_send("a/mail", 1, y, actor="second/codex")["why"])
        b = self.s.take_send("a/mail", 1, x, actor="first/claude")
        self.assertEqual((b["ok"], b["changed"]), (True, True))
        self.assertFalse(self.s.take_send("a/mail", 1, y, actor="second/codex")["ok"])
        self.s.mark_used("a/mail", 1, actor="first/claude", claim=x)
        self.s.set_approval("a/mail", 1, "changed", "A fourth")
        self.assertIn("second/codex", self.s.take_send("a/mail", 1, actor="other")["why"])      # Hi may still be on its way
        self.assertTrue(self.s.take_send("a/mail", 1, y, release=True, actor="second/codex")["ok"])
        self.assertEqual(self.s.take_send("a/mail", 1, actor="other")["approval"]["unfinished"], [])

    def test_used_does_not_end_the_claim_of_another_mail_when_the_human_swaps_the_words(self):
        one = {"text": "Approve", "approve": True, "value": "A"}
        for lapsed in (False, True):
            with self.subTest(lapsed=lapsed):
                self.steps(one, dict(one, text="Approve this too", value="B"))
                x, y = (self.s.take_send("a/mail", i, actor=who)["claim"] for i, who in enumerate(("first/claude", "second/codex")))
                for i, words in enumerate("BA"):
                    self.s.set_approval("a/mail", i, "changed", words)
                if lapsed:
                    self.lapse()
                self.s.mark_used("a/mail", 0, actor="second/codex", claim=y)
                third = self.s.take_send("a/mail", 1, actor="third")
                if lapsed:
                    self.assertEqual([r["by"] for r in third["approval"]["unfinished"]], ["first/claude"])
                else:
                    self.assertIn("first/claude", third["why"])
                    self.assertTrue(self.s.mark_used("a/mail", 1, actor="first/claude", claim=x)["changed"])

    def test_used_without_a_code_settles_words_that_the_human_swapped(self):
        one = {"text": "Approve", "approve": True, "value": "A"}
        for lapsed in (False, True):
            with self.subTest(lapsed=lapsed):
                self.steps(one, dict(one, text="Approve this too", value="B"))
                for i, who in enumerate(("first/claude", "second/codex")):
                    self.s.take_send("a/mail", i, actor=who)
                for i, words in enumerate("BA"):
                    self.s.set_approval("a/mail", i, "changed", words)
                if lapsed:
                    self.lapse()
                for i in (0, 1):
                    self.s.mark_used("a/mail", i, actor="other")
                for i, words in enumerate("BA"):
                    self.s.set_approval("a/mail", i, "clear")
                    self.s.set_approval("a/mail", i, "changed", words)
                    got = self.s.take_send("a/mail", i, actor="third")
                    self.assertEqual((got["ok"], got["approval"]["unfinished"]), (True, []))
                    self.s.take_send("a/mail", i, got["claim"], release=True, actor="third")

    def test_used_after_a_swap_that_wrote_no_moves(self):
        """A board from before claims moved along: both holders can end their own, and only their own."""
        sam, ann = self.mails("sam", "ann")
        for first in (0, 1):
            with self.subTest(first=first):
                self.steps(ann, sam)
                codes = [self.s.take_send("a/mail", i, actor=who)["claim"] for i, who in enumerate(("first/claude", "second/codex"))]
                self.steps(sam, ann)
                c = st.connect(self.db)
                for seq, d in c.execute("SELECT seq, detail FROM events WHERE kind='updated'").fetchall():
                    d = json.loads(d)
                    d.pop("sends_moved", None)
                    c.execute("UPDATE events SET detail=? WHERE seq=?", (json.dumps(d), seq))
                c.commit()
                c.close()
                for i in (first, 1 - first):
                    self.assertFalse(self.s.take_send("a/mail", i, actor="third")["ok"])
                    self.assertTrue(self.s.mark_used("a/mail", i, actor="x", claim=codes[1 - i])["changed"])

    def test_a_claim_from_before_claims_moved_along(self):
        sam, ann = self.mails("sam", "ann")
        self.steps(ann, sam)
        self.s.take_send("a/mail", 1, actor=NAME)
        self.steps(ann)
        c = st.connect(self.db)
        for seq, d in c.execute("SELECT seq, detail FROM events WHERE kind='updated'").fetchall():
            d = json.loads(d)
            d.pop("sends_moved", None)
            c.execute("UPDATE events SET detail=? WHERE seq=?", (json.dumps(d), seq))
        c.commit()
        c.close()
        self.steps(ann, {"text": "Look"})                                           # its number has no step: no error
        self.assertTrue(self.s.approvals("a/mail", 0)[0]["ready"])
        self.steps(ann, {"text": "Look"}, sam)
        self.assertFalse(self.s.take_send("a/mail", 2, actor="other/codex")["ok"])

    def test_the_same_words_twice_are_two_mails_when_one_is_used(self):
        one = {"text": "Approve", "approve": True, "value": "Hello"}
        self.steps(one, dict(one, text="Approve this too"))
        self.s.take_send("a/mail", 0, actor=NAME)
        self.s.mark_used("a/mail", 1, actor="other/codex")
        self.assertFalse(self.s.take_send("a/mail", 0, actor="other/codex")["ok"])

    def test_another_recipient_is_another_mail(self):
        mail = {"text": "Approve", "approve": True, "value": "Hello", "to": "sam@example.com"}
        self.steps(mail)
        a = self.s.take_send("a/mail", 0, actor=NAME)
        self.steps(dict(mail, to="bob@example.com"))
        self.assertFalse(self.s.take_send("a/mail", 0, actor="other")["ok"])
        with self.assertRaisesRegex(st.ValidationError, "recipient"):
            self.s.mark_used("a/mail", 0, actor=NAME, claim=a["claim"])
        self.assertTrue(self.s.take_send("a/mail", 0, a["claim"], actor=NAME)["changed"])

    def test_a_claim_is_never_made_shorter(self):
        a = self.take(minutes=60)
        self.assertEqual(self.take(a["claim"])["until"], a["until"])

    def test_refused_when_it_may_not_be_sent(self):
        self.s.set_approval("a/mail", 1, "refused")
        self.assertIn("refused", self.take()["why"])
        self.s.upsert({"project": "P", "title": "Later", "key": "a/later", "steps": [
            {"text": "Approve", "approve": True, "value": "x", "not_before": "2099-01-01T00:00:00Z"}]}, actor=NAME)
        self.assertIn("not decided", self.s.take_send("a/later", 0, actor=NAME)["why"])
        self.s.set_approval("a/later", 0, "as_written")
        self.assertIn("2099", self.s.take_send("a/later", 0, actor=NAME)["why"])
        self.s.set_status("a/later", "cancelled", actor="founder")
        self.assertIn("cancelled", self.s.take_send("a/later", 0, actor=NAME)["why"])
        for bad in (dict(index=0), dict(index=7), dict(minutes=0), dict(minutes=999), dict(actor="founder")):
            with self.assertRaises(st.ValidationError):
                self.s.take_send("a/mail", bad.pop("index", 1), **{"actor": NAME, **bad})

    def test_the_sender_does_not_become_the_owner_and_no_hook_runs(self):
        before = st.connect(self.db).execute("SELECT context FROM owners").fetchall()
        self.take(actor="sender/claude")
        self.assertEqual([tuple(r) for r in st.connect(self.db).execute("SELECT context FROM owners").fetchall()], [tuple(r) for r in before])


class ManyTests(Case):
    def cli(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("FTASK_")}
        env.update(FTASK_DB=str(self.db), FTASK_BY=NAME, CLAUDE_CODE_SESSION_ID="the-same-session")
        return subprocess.run([sys.executable, FTASK, *args], capture_output=True, text=True, env=env, timeout=120)

    def test_programs_at_the_same_moment_one_sends(self):
        for n in range(6):
            self.s.set_approval("a/mail", 1, "changed", text=f"Hello {n}")
            with ThreadPoolExecutor(5) as pool:
                got = list(pool.map(lambda _: self.cli("sending", "a/mail", "2"), range(5)))
            self.assertEqual(sorted(p.returncode for p in got), [0, 1, 1, 1, 1], [p.stderr for p in got])
            self.s.mark_used("a/mail", 1, actor=NAME)

    def test_the_command(self):
        p = self.cli("sending", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (0, "Hello Sam"))
        self.cli("sending", "a/mail", "2", "--claim", p.stderr.split("(claim ")[1][:16], "--release")
        self.assertEqual(self.cli("sending", "a/mail", "2", "--text-only", "--json").returncode, 2)
        p = self.cli("sending", "a/mail", "2", "--json")
        code = json.loads(p.stdout)["claim"]
        self.assertEqual((p.returncode, len(code)), (0, 16))
        p = self.cli("sending", "a/mail", "2")
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("do not send it", p.stderr)
        self.assertEqual(self.cli("approved", "a/mail", "2", "--text-only").stdout, "Hello Sam")     # the one that has it reads it still
        self.assertIn("is sending it", self.cli("approved", "a/mail").stdout)
        self.assertIn("no approved text", self.cli("ready").stdout)
        self.assertEqual(self.cli("sending", "a/mail", "2", "--claim", code, "--release").returncode, 0)
        self.assertIn("step 2", self.cli("ready").stdout)
        self.assertIn("not sent, free", self.cli("show", "a/mail").stdout)
        self.assertEqual(self.cli("sending", "a/mail", "2", "--release").returncode, 2)


class ToolTests(Case):
    """What an agent hears that uses the tools: the server's own code, without the wire."""

    def tool(self, name, **a):
        class Call:
            actor = NAME
        try:
            return mcp.HANDLERS[name](self.s, dict(task="a/mail", step=2, **a), Call)
        except st.ValidationError as e:
            return str(e)

    def test_the_text_comes_with_the_claim_and_only_once(self):
        self.assertEqual(self.tool("ftask_approved")["text"], "Hello Sam")
        a = self.tool("ftask_sending")
        self.assertEqual((a["text"], a["to"]), ("Hello Sam", "sam@example.com"))
        self.assertNotIn("look_first", a)
        self.assertIn("do not send it", self.tool("ftask_sending"))
        self.assertIn("is sending it", self.tool("ftask_approved"))          # an agent that knows only the old way is stopped too
        self.assertEqual(self.tool("ftask_sending", claim=a["claim"])["text"], "Hello Sam")
        self.assertTrue(self.tool("ftask_used")["recorded"])
        self.assertIn("already used", self.tool("ftask_sending"))

    def test_released_and_lapsed(self):
        a = self.tool("ftask_sending")
        self.assertTrue(self.tool("ftask_sending", claim=a["claim"], release=True)["released"])
        self.tool("ftask_sending")
        self.lapse()
        self.assertIn("never said how it ended", self.tool("ftask_sending")["look_first"])


if __name__ == "__main__":
    unittest.main()
