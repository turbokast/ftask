"""Small fixes from a review: tel:/sms: links, login steps that name extra sign-in hosts, refusals that say
what to do instead."""
from helpers import TempDbCase
from ftask import store as st


class SmallFixesTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def add(self, steps):
        return self.s.upsert({"project": "P", "title": "t", "key": "k", "steps": steps}, actor="agent")["task"]

    def test_a_wait_for_a_day_that_does_not_exist_is_refused(self):
        job = {"project": "Agents", "title": "t", "key": "ops"}
        for bad in ("date 2026-13-45 (the agent does this)", "date 2027-02-29", "date 2027-1-5", "Date 2026-02-30", "date 2026-12-325", "date 2026-12-32nd"):
            with self.subTest(wait=bad), self.assertRaises(st.ValidationError) as e:
                self.s.upsert({**job, "waiting_on": bad}, actor="agent")
            self.assertIn("not a day in the calendar", str(e.exception))
        t = self.s.upsert({**job, "waiting_on": "date 2028-02-29 (the agent does this)"}, actor="agent")["task"]
        with self.assertRaises(st.ValidationError):
            self.s.set_status(t["id"], "waiting", waiting_on="date 2026-02-30", actor="agent")
        self.assertEqual(self.s.get(t["id"])["waiting_on"], "date 2028-02-29 (the agent does this)")
        self.s.upsert({**job, "waiting_on": "the date Sam gave us"}, actor="agent")

    def test_tel_and_sms_links(self):
        t = self.add([{"text": "Ring", "link": "tel:+447700900123"}, {"text": "Text", "link": "sms:07700900123"}])
        self.assertEqual([x["link"] for x in t["steps"]], ["tel:+447700900123", "sms:07700900123"])
        self.assertEqual([x["link"] for x in self.add([{"text": "Look", "link": "/x/ask"}, {"text": "Look", "link": "/x/my-week/older"}])["steps"]],
                         ["/x/ask", "/x/my-week/older"])            # a page of the board itself
        for bad in ("/api/logout", "//evil.example", "/x//evil.example", "/x/../api/tasks", "/x/ask?do=1", "/x/ask#x", "x/ask"):
            with self.assertRaises(st.ValidationError):
                self.add([{"text": "Look", "link": bad}])
        for bad in ("tel:call-me", "sms:", "javascript:alert(1)", "ftp://x"):
            with self.subTest(link=bad), self.assertRaises(st.ValidationError) as e:
                self.add([{"text": "x", "link": bad}])
            self.assertTrue("tel:" in str(e.exception) or "phone number" in str(e.exception))

    def test_long_choice_says_where_the_detail_goes(self):
        with self.assertRaises(st.ValidationError) as e:
            self.add([{"text": "Pick", "choices": ["a" * 201, "b"]}])
        self.assertIn("--why", str(e.exception))

    def test_agent_credential_refusal_says_what_to_do(self):
        t = self.add([{"text": "x"}])
        with self.assertRaises(st.ValidationError) as e:
            self.s.set_note(t["id"], "key: sk-ant-api03-" + "A" * 80, actor="agent/claude")
        self.assertIn("your own secrets store", str(e.exception))   # no --secret step in the open-source edition
