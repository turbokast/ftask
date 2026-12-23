"""A step's brief (all the facts and an easy call script on call tasks): facts, history and a
script, validated, stored with the step, drawn by the board, and never shown on air."""
from helpers import TempDbCase
from ftask import redact, server
from ftask import store as st

BRIEF = {"facts": [["Ask for", "Sam"], ["Website", "https://example.com/"]],
         "history": [["Tue 8 Dec 12:10", "No answer"]],
         "script": [{"title": "Say who you are", "say": "Hi, it's Sam from Acme.", "note": "Pause."}, {"title": "If they say...", "say": "", "note": "x"}]}


class BriefTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def add(self, brief):
        return self.s.upsert({"project": "Calls", "title": "Ring", "key": "c", "steps": [
            {"text": "Website £500 · Example Cafe, Anytown", "value": "07000 000000", "choices": ["No answer", "Interested"], "multi": True,
             "brief": brief}]}, actor="agent")["task"]

    def test_a_brief_is_stored_with_its_step(self):
        t = self.add(BRIEF)
        b = t["steps"][0]["brief"]
        self.assertEqual(b["facts"][0], ["Ask for", "Sam"])
        self.assertEqual(b["script"][1], {"title": "If they say...", "note": "x"})     # an empty "say" is left out
        self.assertEqual(b["history"], [["Tue 8 Dec 12:10", "No answer"]])

    def test_bad_briefs_are_refused(self):
        for bad in ({"facts": "x"}, {"facts": [["a"]]}, {"other": []}, {"script": [{"say": "no title"}]},
                    {"facts": [["a", "b"]] * 31}, {"script": [{"title": "t", "say": 3}]}):
            with self.subTest(bad=bad), self.assertRaises(st.ValidationError):
                self.add(bad)

    def test_on_air_the_whole_brief_is_hidden(self):
        t = self.add(BRIEF)
        masked = redact.redact_task(t)
        self.assertEqual(masked["steps"][0]["brief"], {"hidden": True})
        self.assertNotIn("Sam", repr(masked["steps"][0]))

    def test_the_page_draws_briefs(self):
        page = server.UI_PATH.read_text(encoding="utf-8")
        for needle in ("function briefEl(", "Call script", "brief-facts", "Call details and script hidden on stream."):
            self.assertIn(needle, page)
